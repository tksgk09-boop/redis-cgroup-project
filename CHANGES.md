# Redis 컨테이너(cgroup) 메모리 한도 자동 인식 및 경고 기능 (기능 1)

## 1. 무엇을 왜 바꿨나요?
기존 Redis는 리눅스 컨테이너(cgroup)의 메모리 한도를 스스로 읽지 못해, 한도를 넘으면 리눅스(OOM Killer)에게 강제 종료당합니다.
이를 막기 위해 Redis가 스스로 컨테이너 메모리 한도를 읽어 `maxmemory`를 설정·조정하고, 한도에 가까워지면 경고를 띄우는 기능을 추가했습니다.

## 2. 수정한 파일 2개와 변경 내용
1. `src/server.h`
   - `struct redisServer` 구조체 안에 컨테이너 메모리 한도(`cgroup_memory_limit`), 자동 설정 여부, 변동 횟수, 경고 상태 등을 저장할 변수 7개를 추가했습니다.
2. `src/server.c`
   - `readCgroupMemoryLimit()` 추가: 리눅스의 `/proc/self/cgroup` 및 `/sys/fs/cgroup/.../memory.max` 파일을 열어서 현재 컨테이너의 메모리 한도 숫자를 읽어옵니다.
   - `updateCgroupLimitAndCheckWarning()` 추가:
     (1) 켜질 때(`initServer`): 컨테이너 한도의 80%로 `maxmemory`를 자동 설정하고 `allkeys-lru` 청소 모드를 켭니다.
     (2) 실행 중(`serverCron`): 0.1초마다 감시하다가 컨테이너 한도가 바뀌면 `maxmemory`도 다시 맞추고 필요 시 데이터를 즉시 청소합니다.
     (3) 상한 근접 경고: 메모리 사용량이 `maxmemory`의 85%를 넘으면 `[MEMORY-WARNING]` 경고문을 출력합니다.
   - `genRedisInfoString()` 수정: `INFO memory` 명령어를 치면 위 모든 상태가 화면에 표시되도록 추가했습니다.
