"""스킬(2-E 앞부분): 사용자가 로컬에서 승인한 SKILL.md 묶음. 실행 파일은 없다.

저장 위치(모두 ~/.ohbuba 아래):
- drafts/<id>/        초안. 초안 전용 도구만 쓴다(.md만, 100KB 이하, 경로 탈출·링크 거부)
- skills/<이름>/      승인된 스킬(SKILL.md, references/*.md, versions/). 모델은 읽기만
- registry.json       이름·종류·버전·해시·승인 시각·켜짐·범위. 모델은 읽기·쓰기 모두 금지(600)
- skill_trash/        삭제한 스킬(7일). 모델은 읽기·쓰기 모두 금지
"""
