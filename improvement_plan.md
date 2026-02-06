# Project Plan: 미완성 개선 관련 계획 새워보자

## Notes

### 우선순위
1순위: db.py 완성 (현재 동작하지 않는 부분), 2순위: ast_visitor.py 구현 (성능 개선), 3순위: 에러 처리 (안정성), 4순위: 성능 최적화, 5순위: 새 도구 추가, 6순위: 테스트 시스템

### 기술적 고려사항
- libclang 버전 호환성 유지, SQLite WAL 모드 활용, 메모리 효율적인 스트리밍 처리, 스레드 안전성 보장

### 사용자 경험
Claude 사용자가 직관적으로 사용할 수 있도록 명확한 도구 설명과 에러 메시지 제공, 대용량 프로젝트에서도 빠른 응답 시간 보장

## Tasks Overview
- [ ] db.py 파일 완성
  - [ ] query_callers 메서드 완성
  - [ ] 누락된 쿼리 메서드 추가
  - [ ] 에러 처리 강화
- [ ] ast_visitor.py 완전 구현
  - [ ] ASTVisitor 클래스 완성
  - [ ] 심볼 추출 로직 개선
  - [ ] 호출 관계 추적 개선
  - [ ] analyzer.py와 통합
- [ ] 에러 처리 및 로깅 시스템 개선
  - [ ] 중앙화된 로깅 설정
  - [ ] libclang 에러 처리
  - [ ] 데이터베이스 에러 복구
  - [ ] 사용자 친화적 에러 메시지
- [ ] 성능 최적화
  - [ ] 메모리 사용량 최적화
  - [ ] 데이터베이스 쿼리 최적화
  - [ ] 캐싱 전략 개선
  - [ ] 병렬 처리 최적화
- [ ] 새로운 MCP 도구 추가
  - [ ] get_class_hierarchy 도구
  - [ ] find_callees 도구
  - [ ] get_call_path 도구
  - [ ] analyze_complexity 도구
- [ ] 테스트 및 검증 시스템 구축
  - [ ] 단위 테스트 작성
  - [ ] 통합 테스트 구현
  - [ ] 성능 벤치마크
  - [ ] 회귀 테스트 자동화

## Detailed Tasks

### 1. db.py 파일 완성
**Description:** 잘린 query_callers 메서드를 완성하고 누락된 쿼리 메서드들을 추가

**Subtasks:**
- [ ] query_callers 메서드 완성
  - Description: 현재 잘린 상태인 query_callers 메서드를 완전히 구현
- [ ] 누락된 쿼리 메서드 추가
  - Description: analyzer.py에서 호출하는 query_functions, query_class_info, query_file_symbols, query_file_dependencies 메서드들이 완전히 구현되었는지 확인하고 누락된 부분 보완
- [ ] 에러 처리 강화
  - Description: 데이터베이스 연결 실패, SQL 오류 등에 대한 예외 처리 추가

### 2. ast_visitor.py 완전 구현
**Description:** 현재 미완성 상태인 AST 방문자 클래스를 완전히 구현하여 analyzer.py에서 활용할 수 있도록 함

**Subtasks:**
- [ ] ASTVisitor 클래스 완성
  - Description: _process 메서드와 _traverse 메서드의 로직을 완전히 구현
- [ ] 심볼 추출 로직 개선
  - Description: 클래스, 함수, 변수 등 모든 C++ 심볼을 정확히 추출하는 로직 구현
- [ ] 호출 관계 추적 개선
  - Description: 함수 호출 관계를 정확히 추적하고 저장하는 로직 구현
- [ ] analyzer.py와 통합
  - Description: 완성된 ASTVisitor를 analyzer.py의 _walk_ast 메서드 대신 사용하도록 리팩토링

### 3. 에러 처리 및 로깅 시스템 개선
**Description:** 전체 시스템의 안정성을 위한 포괄적인 에러 처리와 로깅 시스템 구축

**Subtasks:**
- [ ] 중앙화된 로깅 설정
  - Description: 모든 모듈에서 일관된 로깅 포맷과 레벨을 사용하도록 로깅 설정 통합
- [ ] libclang 에러 처리
  - Description: libclang 파싱 실패, 메모리 부족 등의 상황에 대한 견고한 에러 처리
- [ ] 데이터베이스 에러 복구
  - Description: DB 연결 실패, 트랜잭션 롤백 등의 상황에서 자동 복구 메커니즘 구현
- [ ] 사용자 친화적 에러 메시지
  - Description: Claude 사용자가 이해하기 쉬운 에러 메시지와 해결 방법 제시

### 4. 성능 최적화
**Description:** 대용량 C++ 프로젝트에서도 빠르게 동작하도록 성능 최적화

**Subtasks:**
- [ ] 메모리 사용량 최적화
  - Description: 대용량 파일 처리 시 메모리 사용량을 줄이는 스트리밍 방식 구현
- [ ] 데이터베이스 쿼리 최적화
  - Description: 자주 사용되는 쿼리의 성능을 개선하고 추가 인덱스 생성
- [ ] 캐싱 전략 개선
  - Description: 파일 해시 기반 캐싱을 더 효율적으로 만들고 메모리 캐시 추가
- [ ] 병렬 처리 최적화
  - Description: CPU 코어 수에 따른 동적 스레드 풀 크기 조정 및 작업 분산 개선

### 5. 새로운 MCP 도구 추가
**Description:** Claude가 C++ 코드를 더 효과적으로 분석할 수 있도록 추가 도구 구현

**Subtasks:**
- [ ] get_class_hierarchy 도구
  - Description: 클래스 상속 계층구조를 시각적으로 보여주는 도구
- [ ] find_callees 도구
  - Description: 특정 함수가 호출하는 모든 함수들을 찾는 도구
- [ ] get_call_path 도구
  - Description: 두 함수 간의 호출 경로를 찾는 도구
- [ ] analyze_complexity 도구
  - Description: 함수나 클래스의 복잡도를 분석하는 도구

### 6. 테스트 및 검증 시스템 구축
**Description:** 코드 품질과 안정성을 보장하기 위한 포괄적인 테스트 시스템

**Subtasks:**
- [ ] 단위 테스트 작성
  - Description: 각 모듈의 핵심 기능에 대한 단위 테스트 작성
- [ ] 통합 테스트 구현
  - Description: 전체 시스템의 동작을 검증하는 통합 테스트
- [ ] 성능 벤치마크
  - Description: 다양한 크기의 C++ 프로젝트에 대한 성능 측정 및 벤치마크
- [ ] 회귀 테스트 자동화
  - Description: 코드 변경 시 기존 기능이 깨지지 않는지 자동으로 검증

## Progress Tracking

| Task | Status | Completion Date |
|------|--------|----------------|
| db.py 파일 완성 | 🔄 In Progress |  |
| ast_visitor.py 완전 구현 | 🔄 In Progress |  |
| 에러 처리 및 로깅 시스템 개선 | 🔄 In Progress |  |
| 성능 최적화 | 🔄 In Progress |  |
| 새로운 MCP 도구 추가 | 🔄 In Progress |  |
| 테스트 및 검증 시스템 구축 | 🔄 In Progress |  |
