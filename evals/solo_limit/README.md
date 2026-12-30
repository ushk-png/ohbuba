# solo가 틀리는 지점 찾기

흐름이나 하네스를 만들거나 비교하지 않는다. 유형마다 난이도(1~5)를 올리며 **solo(도구를 쓰는 OhBuba 에이전트 한 명)가 어디서부터 틀리는지**만 잰다.

## 파일
- `sl_gen.py`: 13개 유형의 문제 생성기와 채점기. `GENERATORS[유형](난이도, 회차) -> Task`. 같은 (유형, 난이도, 회차)는 같은 문제다.
  정답과 숨긴 시험은 `Task` 안(작업 폴더 밖)에만 있고, 작업 폴더에는 `files`만 들어간다.
- `sl_run.py`: 러너. 제품 실행기(`evals/phase1/harness.py`의 `Env`)로 실제 도구·승인·기록 경로를 그대로 쓴다.
  승인 규칙과 "작업 폴더에서 바로 고치기"는 flow-long과 같은 것(`evals/flow_sim/long/long_run.py`)을 가져다 쓴다.
- `tests/test_solo_limit.py`: 모델 없이 생성기·채점기·판정 규칙을 확인한다(정답은 통과, 틀린 것은 적발, 같은 시드는 같은 문제).

## 쓰기
```sh
export PYTHONPATH=$PWD/src:$PWD/tests
python evals/solo_limit/sl_run.py selfcheck            # 모델 없이 문제 생성·채점 확인
python evals/solo_limit/sl_run.py fake                 # 가짜 모델로 실행 경로 확인
python evals/solo_limit/sl_run.py round --cap 50       # 실제 모델. 유형마다 지금 난이도를 한 걸음(실행해 + 상한을 받은 뒤에만)
python evals/solo_limit/sl_run.py status               # 모델 호출 없이 지금까지의 판정
python evals/solo_limit/sl_run.py review 키 invalid "이유"   # 틀린 답을 읽고 solo의 실패가 아니라고 가린 시도
python evals/solo_limit/sl_run.py reset 유형           # 채점을 고쳤으면 그 유형의 기록을 치우고 처음부터 센다
```
결과는 `reports/solo-limit/runs/*.json`에 시도마다 남고, 같은 명령을 다시 돌려도 끝난 시도는 건너뛴다.

## 판정 규칙(지시서)
한 단계 3번. 3/3이면 올림, 2/3이면 3번 더(6번 중 4~5번이면 올림, 3번 이하면 멈춤), 1/3 이하면 멈춘다. 멈춘 난이도가 "틀리는 지점"이다. 5단계까지 올라가면 "solo로 충분"이다.
틀린 답은 사람이 읽고 문제·채점·도구 잘못이면 `review ... invalid`로 표시해 세지 않고, 대신 새 시도를 더 돌린다.

## 한계
- 코드 유형(fix, make)은 난이도마다 명세가 같고 숨은 무작위 시험 사례만 회차마다 다르다.
- 채점은 가능한 한 코드지만 `conflict`, `false`, `toolfail`은 답 글의 표현(키워드)으로 본다. 그래서 틀린 답을 반드시 읽는다.
- 에이전트의 셸 안에서 하는 일까지는 막지 못한다(승인 규칙은 실수 막이일 뿐 격리가 아니다).
