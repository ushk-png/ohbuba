"""대화 목록에서 고르면 바로 이어가고, 지난 메시지를 채팅 화면에 다시 보인다."""

import pathlib

STATIC = pathlib.Path("src/ohbuba/gateway/web/static")


def test_clicking_a_row_continues_the_conversation_and_redraws_past_messages():
    hist = (STATIC / "history.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "b.onclick = function () { selectRow(item.id); };" in hist  # 행을 누르면 바로 이어가기
    body = hist[hist.index("function selectRow"):hist.index("// ------------------------------------------------------------ 읽기 전용 보기")]
    # 읽기 보기는 휴지통 대화에만 연다. 지금 대화를 다시 눌러도, 실행 중이어도 읽기 보기로 가지 않는다
    assert body.count("openView(id)") == 1 and "deleted_ts" in body
    assert "showIfEmpty" in body and "r.busy" in body and "note(" in body
    assert 'op: "continue"' in hist and "OhbubaChat.showPast" in hist
    assert "window.OhbubaChat" in app and "drawPast" in app and "pastPending" in app
