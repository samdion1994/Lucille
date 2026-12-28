"""Coverage for the copybook content cache observability/config API.

Targets the module-level file content cache helpers in
``src/lucille/cobol/preprocess/copybook_expander.py``:

  - clear_file_cache()
  - set_file_cache_size()
  - get_file_cache_stats()
  - _cached_read_file() hit/miss, LRU eviction and warning replay
  - convert_to_utf8() lossy-decode warning emission
  - read_file_with_encoding() error handling
"""

import pytest

from lucille.cobol.preprocess import EncodingError
from lucille.cobol.preprocess.copybook_expander import (
    _cached_read_file,
    clear_file_cache,
    convert_to_utf8,
    get_file_cache_stats,
    read_file_with_encoding,
    set_file_cache_size,
)


@pytest.fixture(autouse=True)
def _reset_cache():
    """Each test starts and ends with a clean cache."""
    clear_file_cache()
    yield
    clear_file_cache()


class TestCacheStats:
    def test_stats_initially_empty(self):
        stats = get_file_cache_stats()
        assert stats["size"] == 0
        assert stats["hits"] == 0
        assert stats["misses"] == 0
        assert stats["evictions"] == 0
        assert stats["max_size"] >= 1

    def test_clear_resets_counters(self, tmp_path):
        f = tmp_path / "A.cpy"
        f.write_text("01 A.")
        _cached_read_file(str(f))  # one miss
        assert get_file_cache_stats()["misses"] == 1

        clear_file_cache()
        stats = get_file_cache_stats()
        assert stats["size"] == 0
        assert stats["misses"] == 0
        assert stats["hits"] == 0


class TestCachedRead:
    def test_miss_then_hit(self, tmp_path):
        f = tmp_path / "MEMBER.cpy"
        f.write_text("01 MEMBER-REC.")

        first = _cached_read_file(str(f))
        second = _cached_read_file(str(f))
        assert first == second == "01 MEMBER-REC."

        stats = get_file_cache_stats()
        assert stats["misses"] == 1
        assert stats["hits"] == 1
        assert stats["size"] == 1

    def test_lru_eviction(self, tmp_path):
        original_max = get_file_cache_stats()["max_size"]
        set_file_cache_size(2)
        try:
            for name in ("A", "B", "C"):
                p = tmp_path / f"{name}.cpy"
                p.write_text(f"01 {name}.")
                _cached_read_file(str(p))

            stats = get_file_cache_stats()
            # Capacity 2 with 3 distinct files forces at least one eviction.
            assert stats["size"] == 2
            assert stats["evictions"] >= 1
        finally:
            # Restore the original cache size for subsequent tests.
            set_file_cache_size(original_max)

    def test_warning_replay_on_cache_hit(self, tmp_path):
        """Lossy-decode diagnostics recorded on first read replay on hit."""
        # cp037 (EBCDIC) bytes that include an unmappable value -> replacement.
        f = tmp_path / "LOSSY.cpy"
        # 0xFF maps to a replacement char under several EBCDIC tables; using a
        # forced encoding override of 'ascii' guarantees a lossy decode of a
        # high byte regardless of platform codec tables.
        f.write_bytes(b"01 A.\xff")

        first_warnings: list[str] = []
        _cached_read_file(str(f), encoding_override="ascii", warnings=first_warnings)
        assert any("Lossy decode" in w for w in first_warnings)

        # Second read is a cache hit; recorded warnings must be replayed.
        replay_warnings: list[str] = []
        _cached_read_file(str(f), encoding_override="ascii", warnings=replay_warnings)
        assert any("Lossy decode" in w for w in replay_warnings)
        assert get_file_cache_stats()["hits"] == 1


class TestExpandedMemberCache:
    def test_reuses_nested_expansion_and_replays_metadata(self, tmp_path, monkeypatch):
        from lucille.cobol.api import cached_copybook_lookups
        from lucille.cobol.preprocess import copybook_expander, expand_copybooks

        copybook_dir = tmp_path / "copybooks"
        copybook_dir.mkdir()
        (copybook_dir / "OUTER.cpy").write_text("       COPY INNER.\n")
        (copybook_dir / "INNER.cpy").write_text("       01 OLD-NAME PIC X.\n")
        source = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CACHE-TEST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY OUTER REPLACING ==OLD-NAME== BY ==NEW-NAME==.\n"
        )
        reads = 0
        original_read_member = copybook_expander._read_member

        def count_reads(*args, **kwargs):
            nonlocal reads
            reads += 1
            return original_read_member(*args, **kwargs)

        monkeypatch.setattr(copybook_expander, "_read_member", count_reads)
        with cached_copybook_lookups():
            first = expand_copybooks(
                source, [str(copybook_dir)], preserve_source_locations=True
            )
            second = expand_copybooks(
                source, [str(copybook_dir)], preserve_source_locations=True
            )

        assert reads == 2
        assert second.expanded_source == first.expanded_source
        assert len(second.included_copybooks) == 2
        assert second.max_depth_reached == first.max_depth_reached == 2
        assert (
            second.replaced_names == first.replaced_names == {"OLD-NAME": ["NEW-NAME"]}
        )
        assert any(
            path == str(copybook_dir / "INNER.cpy")
            for path, _line in second.source_location_map.values()
        )

    def test_replaced_names_replay_when_sibling_already_used_same_mapping(
        self, tmp_path
    ):
        from lucille.cobol.api import cached_copybook_lookups
        from lucille.cobol.preprocess import expand_copybooks

        copybook_dir = tmp_path / "copybooks"
        copybook_dir.mkdir()
        declaration = "       01 OLD-NAME PIC X.\n"
        (copybook_dir / "FIRST.cpy").write_text(declaration)
        (copybook_dir / "SECOND.cpy").write_text(declaration)
        replacing = " REPLACING ==OLD-NAME== BY ==NEW-NAME==.\n"
        first_source = (
            "       COPY SECOND" + replacing + "       COPY FIRST" + replacing
        )
        second_source = "       COPY SECOND" + replacing
        with cached_copybook_lookups():
            expand_copybooks(first_source, [str(copybook_dir)])
            result = expand_copybooks(second_source, [str(copybook_dir)])

        assert result.replaced_names == {"OLD-NAME": ["NEW-NAME"]}

    def test_validation_warnings_are_replayed_on_cache_hit(self, tmp_path):
        from lucille.cobol.api import cached_copybook_lookups
        from lucille.cobol.preprocess import expand_copybooks

        copybook_dir = tmp_path / "copybooks"
        copybook_dir.mkdir()
        (copybook_dir / "EMPTY.cpy").write_text("      * only a comment\n")
        with cached_copybook_lookups():
            first = expand_copybooks("       COPY EMPTY.\n", [str(copybook_dir)])
            second = expand_copybooks("       COPY EMPTY.\n", [str(copybook_dir)])

        assert first.statistics.warnings == second.statistics.warnings
        assert any(
            "contains only comments" in warning
            for warning in second.statistics.warnings
        )

    def test_cache_hit_still_enforces_expansion_size_limit(self, tmp_path):
        from lucille.cobol.api import cached_copybook_lookups
        from lucille.cobol.preprocess import (
            TotalExpansionSizeExceededError,
            expand_copybooks,
        )

        copybook_dir = tmp_path / "copybooks"
        copybook_dir.mkdir()
        (copybook_dir / "MEMBER.cpy").write_text("       01 MEMBER-FIELD PIC X.\n")
        source = "       COPY MEMBER.\n"
        with cached_copybook_lookups():
            expand_copybooks(source, [str(copybook_dir)])
            with pytest.raises(TotalExpansionSizeExceededError):
                expand_copybooks(source, [str(copybook_dir)], max_total_size=1)

    def test_nested_file_edit_invalidates_shared_expansion(self, tmp_path):
        from lucille.cobol.api import cached_copybook_lookups
        from lucille.cobol.preprocess import expand_copybooks

        copybook_dir = tmp_path / "copybooks"
        copybook_dir.mkdir()
        (copybook_dir / "OUTER.cpy").write_text("       COPY INNER.\n")
        inner = copybook_dir / "INNER.cpy"
        inner.write_text("       01 OLD-FIELD PIC X.\n")
        source = "       COPY OUTER.\n"
        with cached_copybook_lookups():
            first = expand_copybooks(source, [str(copybook_dir)])
            inner.write_text("       01 UPDATED-FIELD PIC X.\n")
            second = expand_copybooks(source, [str(copybook_dir)])

        assert "OLD-FIELD" in first.expanded_source
        assert "UPDATED-FIELD" in second.expanded_source


class TestSetFileCacheSize:
    def test_rejects_non_positive(self):
        with pytest.raises(ValueError):
            set_file_cache_size(0)

    def test_shrinking_evicts_excess(self, tmp_path):
        original_max = get_file_cache_stats()["max_size"]
        set_file_cache_size(10)
        try:
            for name in ("A", "B", "C", "D"):
                p = tmp_path / f"{name}.cpy"
                p.write_text(f"01 {name}.")
                _cached_read_file(str(p))
            assert get_file_cache_stats()["size"] == 4

            # Shrinking below the current population evicts down to the limit.
            set_file_cache_size(2)
            stats = get_file_cache_stats()
            assert stats["max_size"] == 2
            assert stats["size"] == 2
            assert stats["evictions"] >= 2
        finally:
            set_file_cache_size(original_max)


class TestConvertToUtf8Warnings:
    def test_lossy_decode_appends_warning(self):
        warnings: list[str] = []
        # 0x80 is unmappable under ascii -> U+FFFD replacement.
        result = convert_to_utf8(
            b"AB\x80", "ascii", source_label="x.cpy", warnings=warnings
        )
        assert "�" in result
        assert len(warnings) == 1
        assert "x.cpy" in warnings[0]
        assert "Lossy decode" in warnings[0]

    def test_clean_decode_no_warning(self):
        warnings: list[str] = []
        result = convert_to_utf8(b"CLEAN", "ascii", warnings=warnings)
        assert result == "CLEAN"
        assert warnings == []


class TestReadFileWithEncodingErrors:
    def test_missing_file_raises_encoding_error(self):
        with pytest.raises(EncodingError):
            read_file_with_encoding("/nonexistent/dir/missing.cpy")
