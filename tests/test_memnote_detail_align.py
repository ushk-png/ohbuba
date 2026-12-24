"""기억 저장 알림 줄: 내용을 펼쳐 여러 줄이 되어도 같은 줄의 "기억 저장됨 · 취소"가 아래로 내려가지 않게 하는 규칙이 CSS에 있다."""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "src" / "ohbuba" / "gateway" / "web" / "static" / "app.css"


def test_mem_detail_is_top_aligned_so_the_note_stays_on_the_first_line():
    rule = re.search(r"\.mem-detail\{([^}]*)\}", CSS.read_text(encoding="utf-8"))
    assert rule and "vertical-align:top" in rule.group(1)


def test_preview_file_is_current_and_has_no_external_address():
    spec = importlib.util.spec_from_file_location("make_memnote_preview", ROOT / "scripts" / "make_memnote_preview.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = (ROOT / "reports" / "weather-memnote" / "preview.html").read_text(encoding="utf-8")
    assert text == mod.build(), "미리보기가 오래됨: python scripts/make_memnote_preview.py 로 다시 만든다"
    assert "http://" not in text.replace("http://www.w3.org", "") and "https://" not in text
