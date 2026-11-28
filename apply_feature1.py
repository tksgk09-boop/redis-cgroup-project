import os

# 1. src/server.h 수정
with open("src/server.h", "r", encoding="utf-8") as f:
    sh = f.read()

target_h = "    unsigned long long maxmemory;   /* Max number of memory bytes to use */"
addition_h = """    unsigned long long maxmemory;   /* Max number of memory bytes to use */
    /* === [Feature 1: Container cgroup Auto-Limit & Warning] === */
    unsigned long long cgroup_memory_limit;     /* Detected container/cgroup memory limit */
    int cgroup_auto_maxmemory;                  /* 1 if maxmemory was auto-set from cgroup */
    int cgroup_limit_ratio;                     /* Ratio (%) of cgroup limit for maxmemory */
    long long cgroup_limit_change_count;        /* Number of dynamic cgroup limit changes */
    int maxmemory_warn_threshold_perc;          /* Warning threshold (%) of maxmemory */
    int maxmemory_warn_active;                  /* 1 if warning is currently active */
    long long maxmemory_warn_count;             /* Total warning trigger count */"""

if "cgroup_memory_limit;" not in sh:
    assert target_h in sh, "target_h not found in src/server.h"
    sh = sh.replace(target_h, addition_h, 1)
    with open("src/server.h", "w", encoding="utf-8") as f:
        f.write(sh)
    print("[OK] src/server.h 수정 완료!")
else:
    print("[SKIP] src/server.h 는 이미 수정되어 있습니다.")

# 2. src/server.c 수정
with open("src/server.c", "r", encoding="utf-8") as f:
    sc = f.read()

# (A) Cgroup 읽기 및 경고 체크 함수 삽입 (serverCron 바로 위)
target_c1 = "int serverCron(struct aeEventLoop *eventLoop, long long id, void *clientData) {"
addition_c1 = """/* === [Feature 1: Container cgroup Auto-Limit, Dynamic Tracking & Warning] === */
static unsigned long long parseCgroupLimitFile(const char *path) {
    FILE *fp = fopen(path, "r");
    if (!fp) return 0;
    char buf[128];
    unsigned long long limit = 0;
    if (fgets(buf, sizeof(buf), fp) != NULL) {
        if (strncmp(buf, "max", 3) != 0) {
            unsigned long long val = strtoull(buf, NULL, 10);
            /* 1MB 이상 ~ 1TB 이하일 때 유효한 컨테이너 한도로 인정 */
            if (val >= (1024ULL * 1024ULL) && val <= (1024ULL * 1024ULL * 1024ULL * 1024ULL)) {
                limit = val;
            }
        }
    }
    fclose(fp);
    return limit;
}

unsigned long long readCgroupMemoryLimit(void) {
    unsigned long long limit = 0;

    /* 1순위: 테스트/시연용 가상 파일 (/tmp/redis_cgroup_memory.max) */
    limit = parseCgroupLimitFile("/tmp/redis_cgroup_memory.max");
    if (limit > 0) return limit;

    /* 2순위: /proc/self/cgroup 을 읽어 현재 프로세스가 속한 정확한 cgroup(systemd-run/Docker) 경로 추적 */
    FILE *cg = fopen("/proc/self/cgroup", "r");
    if (cg) {
        char line[512];
        while (fgets(line, sizeof(line), cg) != NULL) {
            char *colon = strchr(line, ':');
            if (!colon) continue;
            char * second_colon = strchr(colon + 1, ':');
            if (!second_colon) continue;
            char *subpath = second_colon + 1;
            char *nl = strchr(subpath, '\\n');
            if (nl) *nl = '\\0';

            char fullpath[1024];
            snprintf(fullpath, sizeof(fullpath), "/sys/fs/cgroup%s/memory.max", subpath);
            limit = parseCgroupLimitFile(fullpath);
            if (limit > 0) {
                fclose(cg);
                return limit;
            }
        }
        fclose(cg);
    }

    /* 3순위: 컨테이너 루트 cgroup v2 / v1 기본 경로 */
    limit = parseCgroupLimitFile("/sys/fs/cgroup/memory.max");
    if (limit > 0) return limit;
    limit = parseCgroupLimitFile("/sys/fs/cgroup/memory/memory.limit_in_bytes");
    return limit;
}

void updateCgroupLimitAndCheckWarning(int is_startup) {
    unsigned long long new_limit = readCgroupMemoryLimit();

    if (new_limit > 0) {
        if (is_startup && server.maxmemory == 0) {
            server.cgroup_memory_limit = new_limit;
            server.cgroup_auto_maxmemory = 1;
            server.maxmemory = (new_limit * (unsigned long long)server.cgroup_limit_ratio) / 100ULL;
            if (server.maxmemory_policy == MAXMEMORY_NO_EVICTION) {
                server.maxmemory_policy = MAXMEMORY_ALLKEYS_LRU;
            }
            serverLog(LL_WARNING,
                "[CGROUP-AUTO] Container memory limit detected (%llu MB). "
                "Auto-setting maxmemory to %llu MB (%d%%, policy: allkeys-lru).",
                new_limit / (1024*1024), server.maxmemory / (1024*1024), server.cgroup_limit_ratio);
        } else if (!is_startup && server.cgroup_auto_maxmemory && new_limit != server.cgroup_memory_limit) {
            unsigned long long old_limit = server.cgroup_memory_limit;
            server.cgroup_memory_limit = new_limit;
            server.maxmemory = (new_limit * (unsigned long long)server.cgroup_limit_ratio) / 100ULL;
            server.cgroup_limit_change_count++;
            serverLog(LL_WARNING,
                "[CGROUP-CHANGE] Container memory limit changed (%llu MB -> %llu MB)! "
                "Adjusted maxmemory to %llu MB (%d%%).",
                old_limit / (1024*1024), new_limit / (1024*1024),
                server.maxmemory / (1024*1024), server.cgroup_limit_ratio);
            if (zmalloc_used_memory() > server.maxmemory) {
                performEvictions();
            }
        }
    }

    if (server.maxmemory > 0) {
        size_t used = zmalloc_used_memory();
        double usage_perc = ((double)used / (double)server.maxmemory) * 100.0;
        if (usage_perc >= (double)server.maxmemory_warn_threshold_perc) {
            if (!server.maxmemory_warn_active) {
                server.maxmemory_warn_active = 1;
                server.maxmemory_warn_count++;
                serverLog(LL_WARNING,
                    "[MEMORY-WARNING] Memory usage is approaching maxmemory limit! "
                    "Current: %.1f%% (%zu MB / %llu MB, threshold: %d%%)",
                    usage_perc, used / (1024*1024), server.maxmemory / (1024*1024),
                    server.maxmemory_warn_threshold_perc);
            }
        } else if (usage_perc < (double)(server.maxmemory_warn_threshold_perc - 5)) {
            server.maxmemory_warn_active = 0;
        }
    }
}

int serverCron(struct aeEventLoop *eventLoop, long long id, void *clientData) {"""

# (B) serverCron 안에서 100ms 마다 실시간 체크 호출
target_c2 = "    run_with_period(100) {"
addition_c2 = """    run_with_period(100) {
        updateCgroupLimitAndCheckWarning(0);"""

# (C) initServerConfig 기본값 초기화
target_c3 = "    initConfigValues();"
addition_c3 = """    initConfigValues();
    server.cgroup_memory_limit = 0;
    server.cgroup_auto_maxmemory = 0;
    server.cgroup_limit_ratio = 80;
    server.cgroup_limit_change_count = 0;
    server.maxmemory_warn_threshold_perc = 85;
    server.maxmemory_warn_active = 0;
    server.maxmemory_warn_count = 0;"""

# (D) initServer 부팅 시 최초 1회 cgroup 한도 감지 호출
target_c4 = "    if (server.arch_bits == 32 && server.maxmemory == 0) {"
addition_c4 = """    updateCgroupLimitAndCheckWarning(1);
    if (server.arch_bits == 32 && server.maxmemory == 0) {"""

# (E) INFO memory 출력 항목 추가
target_c5 = '"maxmemory_policy:%s\\r\\n", evict_policy,'
addition_c5 = """"maxmemory_policy:%s\\r\\n"
            "cgroup_memory_limit:%llu\\r\\n"
            "cgroup_memory_limit_human:%.2fM\\r\\n"
            "cgroup_auto_maxmemory:%d\\r\\n"
            "cgroup_limit_change_count:%lld\\r\\n"
            "maxmemory_usage_perc:%.2f%%\\r\\n"
            "maxmemory_warning_state:%s\\r\\n"
            "maxmemory_warning_count:%lld\\r\\n",
            evict_policy,
            server.cgroup_memory_limit,
            (double)server.cgroup_memory_limit / (1024.0 * 1024.0),
            server.cgroup_auto_maxmemory,
            server.cgroup_limit_change_count,
            server.maxmemory ? ((double)zmalloc_used_memory() / (double)server.maxmemory * 100.0) : 0.0,
            server.maxmemory_warn_active ? "WARNING_NEAR_LIMIT" : "NORMAL",
            server.maxmemory_warn_count,"""

if "readCgroupMemoryLimit" not in sc:
    for name, tgt, add in [
        ("c1", target_c1, addition_c1),
        ("c2", target_c2, addition_c2),
        ("c3", target_c3, addition_c3),
        ("c4", target_c4, addition_c4),
        ("c5", target_c5, addition_c5),
    ]:
        assert tgt in sc, f"{name} target not found in src/server.c"
        sc = sc.replace(tgt, add, 1)
    with open("src/server.c", "w", encoding="utf-8") as f:
        f.write(sc)
    print("[OK] src/server.c 수정 완료!")
else:
    print("[SKIP] src/server.c 는 이미 수정되어 있습니다.")
