# 작업창(작업카드 화면) 제안 미리보기

열기: `reports/workbench-window/preview.html`(브라우저로 파일 열기. 서버·외부 주소 없음, 자료는 모두 가짜).
다시 만들기: `python reports/workbench-window/make_preview.py` (`src/`는 읽기만 하고 바꾸지 않는다)

| 파일 | 내용 |
|---|---|
| `proposed.css` | 제안 CSS. 현재 `app.css`의 작업창 규칙(`.workbench`부터 "A2 6.5" 앞까지)을 이것으로 바꿔 끼운 모양이 미리보기다 |
| `frame.js` | 틀 안의 가짜 작업창(목록·상세·기준 고치기·대화 이동·폭 조절 손잡이) |
| `make_preview.py` | 위 둘과 현재 `app.css`를 합쳐 `preview.html`을 만든다. 현재 글자 크기 값 목록도 `app.css`에서 읽어 표로 낸다 |

주의: "내가 요청한 것"과 "끝났다고 볼 기준"은 모양만 보이는 가짜다. 저장 형식은 바꾸지 않았고, 실제 필드 추가는 사용자 승인 뒤에 한다.
