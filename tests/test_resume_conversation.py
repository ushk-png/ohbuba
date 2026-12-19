"""대화 목록에서 고르면 바로 이어가고, 지난 메시지를 채팅 화면에 다시 보인다."""

import pathlib

STATIC = pathlib.Path("src/ohbuba/gateway/web/static")


def test_clicking_a_row_continues_the_conversation_and_redraws_past_messages():
    hist = (STATIC / "history.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "b.onclick = function () { selectRow(item.id); };" in hist  # 행을 누르면 바로 이어가기
    body = hist[hist.index("function selectRow"):hist.index("// ------------------------------------------------------------ 읽기 전용 보기")]
    # 실행 중·휴지통·이미 지금 대화일 때만 읽기 보기를 연다
    assert "r.busy" in body and "deleted_ts" in body and "r.current" in body and "openView(id)" in body
    assert 'op: "continue"' in hist and "OhbubaChat.showPast" in hist
    assert "window.OhbubaChat" in app and "drawPast" in app and "pastPending" in app
