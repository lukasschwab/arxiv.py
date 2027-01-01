"""Behavioral checks for the Atom feed parser."""

from datetime import datetime, timezone
from xml.etree import ElementTree as ET

import pytest

from arxiv import _feed


_FEED = b"""<feed xmlns="http://www.w3.org/2005/Atom"
    xmlns:arxiv="http://arxiv.org/schemas/atom"
    xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults> 12 </opensearch:totalResults>
  <opensearch:startIndex>3</opensearch:startIndex>
  <opensearch:itemsPerPage>1</opensearch:itemsPerPage>
  <entry>
    <id>http://arxiv.org/abs/1234.56789v1</id>
    <updated>2025-01-02T03:04:05Z</updated>
    <published>2025-01-01T03:04:05Z</published>
    <title> A   contract
      test </title>
    <summary>Summary</summary>
    <author><name>Ada</name><arxiv:affiliation>Lab</arxiv:affiliation>
      <arxiv:affiliation/><arxiv:affiliation>University</arxiv:affiliation></author>
    <author><name>Grace</name></author>
    <link href="https://example.org/paper" title="" rel="alternate" type="text/html"/>
    <link href="https://example.org/paper.pdf" title="pdf" type="application/pdf"/>
    <link title="missing href"/>
    <category term="cs.AI"/><category term=""/><category/>
    <arxiv:primary_category term="cs.AI"/>
  </entry>
</feed>"""


@pytest.mark.parametrize("content", [_FEED, bytearray(_FEED)], ids=["bytes", "bytearray"])
def test_parse_preserves_namespaced_feed_fields(content: bytes | bytearray) -> None:
    feed = _feed.parse(content)
    assert feed.malformed is False and feed.error is None
    assert feed.header == _feed.FeedHeader(total_results=12, items_per_page=1, start_index=3)
    assert len(feed.results) == 1
    result = feed.results[0]
    assert result.entry_id == "http://arxiv.org/abs/1234.56789v1"
    assert result.title == " A contract test "
    assert result.summary == "Summary"
    assert result.updated == datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert result.published == datetime(2025, 1, 1, 3, 4, 5, tzinfo=timezone.utc)
    assert [(a.name, a.affiliation) for a in result.authors] == [
        ("Ada", ["Lab", "University"]),
        ("Grace", []),
    ]
    assert [(link.href, link.title, link.rel, link.content_type) for link in result.links] == [
        ("https://example.org/paper", "", "alternate", "text/html"),
        ("https://example.org/paper.pdf", "pdf", "", "application/pdf"),
    ]
    assert result.primary_category == "cs.AI"
    assert result.categories == ["cs.AI", ""]


@pytest.mark.parametrize("content", [b"", b" ", _FEED.removesuffix(b"</feed>")])
def test_malformed_document_returns_no_partial_results(content: bytes) -> None:
    feed = _feed.parse(content)
    assert feed.malformed and isinstance(feed.error, ET.ParseError)
    assert feed.results == [] and feed.header == _feed.FeedHeader()


@pytest.mark.parametrize("definition", [b'"expanded"', b'SYSTEM "file:///secret"'])
def test_rejects_doctype_before_expanding_entities(definition: bytes) -> None:
    doctype = b"<!DOCTYPE feed [<!ENTITY secret " + definition + b">]>"
    feed = _feed.parse(doctype + _FEED.replace(b"Summary", b"&secret;"))
    assert feed.malformed and isinstance(feed.error, ET.ParseError)
    assert "DOCTYPE" in str(feed.error)
    assert feed.results == []
