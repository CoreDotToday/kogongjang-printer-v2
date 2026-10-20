# 코어닷프린트 2.10.6 이 실제로 남긴 파일 (견본)

무선 고장 시험(2026-10-20, 시나리오 A · 시드 7, card_print_v2 tools/chaos run-214026)에서 코어닷프린트 2.10.6 이 쓴 그대로입니다.
토큰 · 연결 키만 SAMPLE 로 바꿨습니다. 판을 올리며 일지 · 보낼 줄 · 설정 형식을 바꿀 때, 새 판이 이 파일들을 읽어
옮기는지 시험하는 데 씁니다 (개편 D1 '일지 · 보낼 줄 하나로').

- node_A · node_B: 프린터가 이 PC 에 (agent) — central_journal.json(끝낸 · 실패 · 넘기던 지시 · 빼 달라), outbox/(보낼 줄 기록)
- node_F: 넘기기만 (forward) — outbox/ 만
- config.json.spool.json: 시험용 흉내 프린터의 대기열 (실제 프로그램 파일 아님)
