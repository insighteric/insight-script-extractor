import json
from pathlib import Path

import pytest

from extractor import core


@pytest.mark.parametrize("raw,want", [
    ("@채널이름", "https://www.youtube.com/@채널이름/videos"),
    ("https://www.youtube.com/@abc", "https://www.youtube.com/@abc/videos"),
    ("youtube.com/@abc/featured", "https://www.youtube.com/@abc/videos"),
    ("https://www.youtube.com/@abc/videos", "https://www.youtube.com/@abc/videos"),
    ("https://www.youtube.com/@abc/shorts", "https://www.youtube.com/@abc/shorts"),
    ("https://www.youtube.com/channel/UC123", "https://www.youtube.com/channel/UC123/videos"),
    ("https://youtu.be/LwFbhXbbj3Y", "https://youtu.be/LwFbhXbbj3Y"),
    ("LwFbhXbbj3Y", "https://www.youtube.com/watch?v=LwFbhXbbj3Y"),
    ("https://www.youtube.com/playlist?list=PL1", "https://www.youtube.com/playlist?list=PL1"),
])
def test_normalize_url(raw, want):
    assert core.normalize_url(raw) == want


def test_normalize_rejects_other_sites():
    with pytest.raises(ValueError):
        core.normalize_url("https://example.com/x")


@pytest.mark.parametrize("raw,want", [("2025-02-24", "20250224"), ("2025.2.4", "20250204"),
                                      ("20250224", "20250224"), ("", None)])
def test_parse_date(raw, want):
    assert core.parse_date(raw) == want


def test_date_range_stops_scan_on_channel_tab(tmp_path):
    job = core.Job(url="https://www.youtube.com/@abc/videos", out_dir=tmp_path, date_after="20250101")
    args = core.build_download_args(job)
    assert "--break-match-filters" in args and "upload_date>=20250101" in args
    assert "--dateafter" not in args          # 같이 있으면 중단 조건이 무시된다
    assert "--force-write-archive" in args
    job2 = core.Job(url="https://www.youtube.com/playlist?list=PL1", out_dir=tmp_path, date_after="20250101")
    args2 = core.build_download_args(job2)
    assert "--break-match-filters" not in args2 and "--dateafter" in args2


def _json3(path: Path, lines: list[str]):
    events = [{"tStartMs": 0, "id": 1}]
    for i, t in enumerate(lines):
        events.append({"tStartMs": i * 1000, "segs": [{"utf8": t}]})
        events.append({"tStartMs": i * 1000 + 900, "aAppend": 1, "segs": [{"utf8": "\n"}]})
    path.write_text(json.dumps({"events": events}, ensure_ascii=False), encoding="utf-8")


def test_merge_picks_one_language_and_joins_sentences(tmp_path):
    _json3(tmp_path / "20250224-제목 [AAAAAAAAAAA].ko.json3", ["안녕하세요 [음악]", "오늘은 조서", "서명을 다룹니다."])
    _json3(tmp_path / "20250224-제목 [AAAAAAAAAAA].ko-orig.json3", ["중복본"])
    _json3(tmp_path / "20240101-옛날 [BBBBBBBBBBB].ko.json3", ["먼저 나온 영상입니다."])
    r = core.merge_folder(tmp_path, chunk_size=1)
    text = r.merged.read_text(encoding="utf-8-sig")
    assert r.videos == 2
    assert "중복본" not in text and "[음악]" not in text
    assert "안녕하세요\n오늘은 조서 서명을 다룹니다." in text
    assert text.index("옛날") < text.index("제목")            # 날짜순
    assert "https://www.youtube.com/watch?v=AAAAAAAAAAA" in text
    assert text.startswith("===== 20240101-옛날")             # 분석기 프롬프트 머리 형식
    assert len(r.chunks) == 2


def test_srt_rollup_dedupe(tmp_path):
    srt = ("1\n00:00:00,000 --> 00:00:02,000\n첫 줄\n\n"
           "2\n00:00:02,000 --> 00:00:04,000\n첫 줄\n둘째 줄\n\n"
           "3\n00:00:04,000 --> 00:00:06,000\n둘째 줄\n셋째 줄입니다.\n")
    p = tmp_path / "20250101-x.ko.srt"
    p.write_text(srt, encoding="utf-8")
    assert [l.text for l in core.parse_srt_vtt(p)] == ["첫 줄", "둘째 줄", "셋째 줄입니다."]


def test_timecodes(tmp_path):
    _json3(tmp_path / "20250101-t [CCCCCCCCCCC].ko.json3", ["a", "b"])
    core.merge_folder(tmp_path, timecodes=True)
    assert "[00:00:01] b" in (tmp_path / core.MERGED_NAME).read_text(encoding="utf-8-sig")


def test_decode_line_cp949():
    assert core.decode_line("한글".encode("cp949")) == "한글"
    assert core.decode_line("한글".encode("utf-8")) == "한글"


def test_diagnose_429():
    assert "429" in core.diagnose("ERROR: HTTP Error 429: Too Many Requests")
