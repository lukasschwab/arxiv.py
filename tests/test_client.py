import unittest
from unittest.mock import MagicMock, call, patch
import arxiv
from datetime import datetime, timedelta
from pytest import approx
from urllib.error import URLError, HTTPError as URLHTTPError
from email.message import Message
from io import BytesIO
from arxiv import _fetch


EMPTY_FEED = (200, b'<feed xmlns="http://www.w3.org/2005/Atom"/>')


class TestClient(unittest.TestCase):
    def test_invalid_format_id(self) -> None:
        with self.assertRaises(arxiv.HTTPError):
            list(arxiv.Client(num_retries=0).results(arxiv.Search(id_list=["abc"])))

    def test_invalid_id(self) -> None:
        results = list(arxiv.Client().results(arxiv.Search(id_list=["0000.0000"])))
        self.assertEqual(len(results), 0)

    def test_nonexistent_id_in_list(self) -> None:
        client = arxiv.Client()
        # Assert thrown error is handled and hidden by generator.
        results = list(client.results(arxiv.Search(id_list=["0808.05394"])))
        self.assertEqual(len(results), 0)
        # Generator should still yield valid entries.
        results = list(client.results(arxiv.Search(id_list=["0808.05394", "1707.08567"])))
        self.assertEqual(len(results), 1)

    def test_default_max_results(self) -> None:
        search = arxiv.Search(query="testing")
        self.assertEqual(search.max_results, 100)

    def test_max_results(self) -> None:
        client = arxiv.Client(page_size=10)
        search = arxiv.Search(query="testing", max_results=2)
        results = [r for r in client.results(search)]
        self.assertEqual(len(results), 2)

    def test_query_page_count(self) -> None:
        client = arxiv.Client(page_size=10)
        client._parse_feed = MagicMock(wraps=client._parse_feed)
        generator = client.results(arxiv.Search(query="testing", max_results=55))
        results = [r for r in generator]

        # NOTE: don't directly assert on call count; allow for retries.
        unique_urls = set()
        for parse_call in client._parse_feed.call_args_list:
            args, _kwargs = parse_call
            unique_urls.add(args[0])

        self.assertEqual(len(results), 55)
        self.assertSetEqual(
            unique_urls,
            {
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=0&max_results=10",
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=10&max_results=10",
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=20&max_results=10",
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=30&max_results=10",
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=40&max_results=10",
                "https://export.arxiv.org/api/query?search_query=testing&id_list=&sortBy=relevance&sortOrder=descending&start=50&max_results=10",
            },
        )

    def test_offset(self) -> None:
        max_results = 10
        search = arxiv.Search(query="testing", max_results=max_results)
        client = arxiv.Client(page_size=10)

        default = list(client.results(search))
        no_offset = list(client.results(search))
        self.assertListEqual(default, no_offset)

        offset = max_results // 2
        half_offset = list(client.results(search, offset=offset))
        self.assertListEqual(default[offset:], half_offset)

        offset_above_max_results = list(client.results(search, offset=max_results))
        self.assertListEqual(offset_above_max_results, [])

    def test_search_results_offset(self) -> None:
        # NOTE: page size is irrelevant here.
        client = arxiv.Client(page_size=15)
        search = arxiv.Search(query="testing", max_results=10)
        all_results = list(client.results(search, offset=0))
        self.assertEqual(len(all_results), 10)

        for offset in [0, 5, 9, 10, 11]:
            client_results = list(client.results(search, offset=offset))
            self.assertEqual(len(client_results), max(0, search.max_results - offset))
            if client_results:
                self.assertEqual(all_results[offset].entry_id, client_results[0].entry_id)

    def test_no_duplicates(self) -> None:
        search = arxiv.Search("testing", max_results=100)
        ids = set()
        for r in arxiv.Client().results(search):
            self.assertFalse(r.entry_id in ids)
            ids.add(r.entry_id)

    @patch("arxiv.urlopen")
    def test_http_error_response(self, mock_open: MagicMock) -> None:
        url = "https://export.arxiv.org/api/query"
        body = BytesIO(b"busy")
        mock_open.side_effect = URLHTTPError(url, 503, "busy", Message(), body)
        self.assertEqual(_fetch(url), (503, b"busy"))
        self.assertTrue(body.closed)
        self.assertEqual(mock_open.call_args.args[0].get_header("User-agent"), arxiv._USER_AGENT)

    @patch("arxiv._fetch", side_effect=URLError("unreachable"))
    @patch("time.sleep")
    def test_network_error(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client(num_retries=1)
        with self.assertRaises(URLError):
            list(client.results(arxiv.Search(query="quantum")))
        self.assertEqual(mock_get.call_count, 2)
        mock_sleep.assert_called_once()

    @patch("arxiv._fetch")
    def test_retry_malformed_first_page(self, mock_get: MagicMock) -> None:
        truncated = (200, b"<feed>")
        client = arxiv.Client(num_retries=1, delay_seconds=0)
        mock_get.side_effect = [truncated, EMPTY_FEED]
        self.assertEqual(list(client.results(arxiv.Search(query="quantum"))), [])
        self.assertEqual(mock_get.call_count, 2)

        mock_get.side_effect = [truncated, truncated]
        with self.assertRaises(arxiv.UnexpectedEmptyPageError) as ctx:
            list(client.results(arxiv.Search(query="quantum")))
        self.assertEqual(ctx.exception.retry, 1)
        self.assertIsNotNone(ctx.exception.raw_feed.error)

    @patch("arxiv._fetch", return_value=(500, b""))
    @patch("time.sleep", return_value=None)
    def test_retry(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        broken_client = arxiv.Client()

        def broken_get() -> arxiv.Result:
            search = arxiv.Search(query="quantum")
            return next(broken_client.results(search))

        self.assertRaises(arxiv.HTTPError, broken_get)

        for num_retries in [2, 5]:
            broken_client.num_retries = num_retries
            try:
                broken_get()
                self.fail("broken_get didn't throw HTTPError")
            except arxiv.HTTPError as e:
                self.assertEqual(e.status, 500)
                self.assertEqual(e.retry, broken_client.num_retries)

    @patch("arxiv._fetch", return_value=EMPTY_FEED)
    @patch("time.sleep", return_value=None)
    def test_sleep_standard(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client()
        url = client._format_url(arxiv.Search(query="quantum"), 0, 1)
        # A client should sleep until delay_seconds have passed.
        client._parse_feed(url)
        mock_sleep.assert_not_called()
        # Overwrite _last_request_dt to minimize flakiness: different
        # environments will have different page fetch times.
        client._last_request_dt = datetime.now()
        client._parse_feed(url)
        mock_sleep.assert_called_once_with(approx(client.delay_seconds, rel=1e-3))

    @patch("arxiv._fetch", return_value=EMPTY_FEED)
    @patch("time.sleep", return_value=None)
    def test_sleep_multiple_requests(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client()
        url1 = client._format_url(arxiv.Search(query="quantum"), 0, 1)
        url2 = client._format_url(arxiv.Search(query="testing"), 0, 1)
        # Rate limiting is URL-independent; expect same behavior as in
        # `test_sleep_standard`.
        client._parse_feed(url1)
        mock_sleep.assert_not_called()
        client._last_request_dt = datetime.now()
        client._parse_feed(url2)
        mock_sleep.assert_called_once_with(approx(client.delay_seconds, rel=1e-3))

    @patch("arxiv._fetch", return_value=EMPTY_FEED)
    @patch("time.sleep", return_value=None)
    def test_sleep_elapsed(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client()
        url = client._format_url(arxiv.Search(query="quantum"), 0, 1)
        # If _last_request_dt is less than delay_seconds ago, sleep.
        client._last_request_dt = datetime.now() - timedelta(seconds=client.delay_seconds - 1)
        client._parse_feed(url)
        mock_sleep.assert_called_once()
        mock_sleep.reset_mock()
        # If _last_request_dt is at least delay_seconds ago, don't sleep.
        client._last_request_dt = datetime.now() - timedelta(seconds=client.delay_seconds)
        client._parse_feed(url)
        mock_sleep.assert_not_called()

    @patch("arxiv._fetch", return_value=EMPTY_FEED)
    @patch("time.sleep", return_value=None)
    def test_sleep_zero_delay(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client(delay_seconds=0)
        url = client._format_url(arxiv.Search(query="quantum"), 0, 1)
        client._parse_feed(url)
        client._parse_feed(url)
        mock_sleep.assert_not_called()

    @patch("arxiv._fetch", return_value=(500, b""))
    @patch("time.sleep", return_value=None)
    def test_sleep_between_errors(self, mock_sleep: MagicMock, mock_get: MagicMock) -> None:
        client = arxiv.Client()
        url = client._format_url(arxiv.Search(query="quantum"), 0, 1)
        try:
            client._parse_feed(url)
        except arxiv.HTTPError:
            pass
        # Should sleep between retries.
        mock_sleep.assert_called()
        self.assertEqual(mock_sleep.call_count, client.num_retries)
        mock_sleep.assert_has_calls(
            [
                call(approx(client.delay_seconds, abs=1e-2)),
            ]
            * client.num_retries
        )
