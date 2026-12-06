"""Knowledge documents must remain retrievable after bounded, overlapping splits."""

import pytest

from app.knowledge import split_text


@pytest.mark.parametrize("text", ["", " ", "\n\t \n"])
def test_empty_knowledge_text_produces_no_chunks(text):
    assert split_text(text) == []


def test_chunks_cover_the_complete_chinese_document_with_bounded_overlap():
    text = "".join(f"{index:04d}北京杭州旅行提示" for index in range(350))
    chunks = split_text(text, chunk_size=800, overlap=120)
    assert len(chunks) > 1
    assert all(0 < len(chunk) <= 800 for chunk in chunks)
    assert text.startswith(chunks[0])
    assert text.endswith(chunks[-1])
    covered_until = 0
    previous_start = -1
    for chunk in chunks:
        start = text.find(chunk, previous_start + 1)
        assert start >= 0, "A chunk must preserve a contiguous span of the original text"
        assert start <= covered_until, "No span may disappear between adjacent chunks"
        covered_until = start + len(chunk)
        previous_start = start
    assert covered_until == len(text)


@pytest.mark.parametrize(
    ("chunk_size", "overlap"), [(0, 0), (10, -1), (10, 10), (10, 11)]
)
def test_invalid_chunk_settings_fail_instead_of_looping(chunk_size, overlap):
    with pytest.raises(ValueError):
        split_text("北京旅行" * 20, chunk_size=chunk_size, overlap=overlap)
