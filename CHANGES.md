# 기능 1: 컨테이너(cgroup) 메모리 한도 자동 인식 및 경고 기능

## 1. 추가된 기능 4가지 요약
1. **초기 한도 자동 설정**: 서버가 켜질 때 컨테이너 메모리 한도(`cgroup`)를 읽어서, `maxmemory`가 설정 안 되어 있으면(`0`이면) **컨테이너 한도의 80%**로 자동 설정하고 `allkeys-lru` 청소 모드를 켭니다.
2. **실시간 한도 변동 반영**: 서버가 켜져 있는 도중에도 0.1초마다 컨테이너 한도 파일을 확인해서, 한도가 바뀌면 **`maxmemory`도 새 한도의 80%로 자동 재조정**하고 메모리가 넘치면 즉시 청소(`performEvictions`)합니다.
3. **상한 근접 경고 로그**: 현재 메모리 사용량이 `maxmemory`의 **85% 이상** 차오르면 서버 화면에 `[MEMORY-WARNING]` 경고문을 띄웁니다. (80% 아래로 내려가면 경고 상태 해제)
4. **`INFO memory` 상태 표시**: `redis-cli info memory`를 쳤을 때 컨테이너 한도, 변동 횟수, 현재 사용률(%), 경고 상태가 출력됩니다.

---

## 2. 파일별 코드 추가·적용 내역

### ① `src/server.h` (변수 7개 추가)
`struct redisServer` 구조체 안의 `maxmemory` 변수 바로 아래에 상태 저장용 변수 7개를 추가했습니다.
- `cgroup_memory_limit`: 읽어온 컨테이너 메모리 한도 (바이트)
- `cgroup_auto_maxmemory`: 자동 설정 작동 여부 (`1`: 켜짐, `0`: 꺼짐)
- `cgroup_limit_ratio`: 컨테이너 한도 대비 `maxmemory` 비율 (기본 `80%`)
- `cgroup_limit_change_count`: 실행 중 컨테이너 한도가 바뀐 횟수
- `maxmemory_warn_threshold_perc`: 경고문을 띄울 기준 사용률 (기본 `85%`)
- `maxmemory_warn_active`: 현재 경고 상태인지 여부 (중복 경고 방지용)
- `maxmemory_warn_count`: 경고가 발생한 총 횟수

### ② `src/server.c` (함수 3개 추가 및 기존 함수 4곳 연결)

**새로 만든 함수 (`serverCron` 바로 위에 추가)**
- `parseCgroupLimitFile()` & `readCgroupMemoryLimit()`:
  `/tmp/redis_cgroup_memory.max`(테스트용) → `/proc/self/cgroup`에서 찾은 현재 프로세스의 실제 `cgroup` 경로(`/sys/fs/cgroup/.../memory.max`) 순서로 파일을 열어 컨테이너 메모리 한도 숫자를 읽어옵니다. (`"max"`라고 적혀 있으면 제한 없음으로 판단해 `0` 반환)
- `updateCgroupLimitAndCheckWarning(int is_startup)`:
  위에서 읽은 한도값으로 `server.maxmemory`를 설정·재조정(`[CGROUP-AUTO]`, `[CGROUP-CHANGE]` 로그 출력)하고, 현재 메모리(`zmalloc_used_memory()`)가 `maxmemory`의 85%를 넘으면 `[MEMORY-WARNING]` 로그를 띄웁니다.

**기존 코드에 연결한 위치 4곳**
1. `initServerConfig()`: 위에서 만든 7개 변수의 초기값(`80%`, `85%`, `0` 등) 세팅
2. `initServer()`: 서버가 처음 켜질 때 `updateCgroupLimitAndCheckWarning(1)`을 1회 호출해 초기 `maxmemory` 자동 설정
3. `serverCron()`: 0.1초(`run_with_period(100)`)마다 `updateCgroupLimitAndCheckWarning(0)`을 호출해 한도 변동 및 85% 경고 실시간 체크
4. `genRedisInfoString()`: `INFO memory` 출력 문자열에 아래 7개 항목 추가
   (`cgroup_memory_limit`, `cgroup_memory_limit_human`, `cgroup_auto_maxmemory`, `cgroup_limit_change_count`, `maxmemory_usage_perc`, `maxmemory_warning_state`, `maxmemory_warning_count`)
