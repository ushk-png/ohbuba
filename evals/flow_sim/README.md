# 다이나믹 플로우 가상 시험

모델이 작업마다 흐름 코드를 직접 쓰는 방식이 더 나은지 제품을 고치기 전에 확인합니다. `src/ohbuba`는 쓰기만 하고 고치지 않습니다.

**실제 모델을 부르므로 사용자가 "실행해"라고 한 뒤에만 돌립니다.** `pytest`는 가짜 모델로만 돌립니다.

```sh
python evals/flow_sim/flow_run.py stage1            # 1차: 흐름 코드를 쓸 수 있는가(36번). agent()는 가짜 답
python evals/flow_sim/flow_run.py pre --scale 1     # 과제마다 A 한 번. 1~5번이 모두 통과하면 --scale 2
python evals/flow_sim/flow_run.py stage2 --scale 1  # 본 시험(방식 4 × 과제 6 × 3번)
python evals/flow_sim/flow_run.py summary           # 모델 호출 없이 지금까지의 판정
```

- 한 번의 실행은 25분 이하입니다. 끝난 시도는 `results.json`에 남으므로 같은 명령을 다시 돌리면 이어 갑니다.
- 전체 상한은 환산 $20입니다(`spend.jsonl`에 호출마다 적음). 흐름 하나는 에이전트 8번, $1, 25분입니다.
- 격리는 `evals/phase1`의 표준(잠근 PATH·HOME, 토큰만 읽기)을 그대로 씁니다. macOS·Linux용입니다.
- 승인 카드는 모두 거절합니다(네 방식에 똑같이 적용). 파일 수정에 카드가 뜨면 러너가 멈춥니다.
- 작업 폴더는 git 저장소입니다. 에이전트는 작업 복사본에서 고치고, 러너가 에이전트마다 그 변경을 작업 폴더에 합칩니다.
- 흐름 코드의 `import`·`__` 거절과 좁힌 내장 함수는 실수 막이이지 보안 경계가 아닙니다.

| 파일 | 내용 |
|---|---|
| `flow.py` | `agent`·`agents`·`log`, 상한, 흐름 코드 실행, 코드 작성 지시 |
| `tasks.py` | 과제 6개의 자료(고정 시드)와 코드 판정 |
| `flows_c/` | 방식 C의 과제별 흐름(본 시험 전에 커밋) |
| `flow_run.py` | 1차·사전·본 시험, 비용, 판정 요약 |
