#define _DARWIN_C_SOURCE
#include <CommonCrypto/CommonDigest.h>
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static void fail(const char *why) {
    fprintf(stderr, "clot: %s\n", why);
    exit(2);
}

static void print_hex(const unsigned char *bytes, size_t count) {
    static const char alphabet[] = "0123456789abcdef";
    for (size_t i = 0; i < count; i++) {
        putchar(alphabet[bytes[i] >> 4]);
        putchar(alphabet[bytes[i] & 15]);
    }
    putchar('\n');
}

struct digest {
    unsigned char bytes[CC_SHA512_DIGEST_LENGTH];
    uint64_t size;
    const char *error;
};

static struct digest digest(const char *file, bool archive) {
    struct digest result = {0};
    int fd = open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || (!archive && (st.st_mode & 0111))) {
        result.error = "expected plain frozen inputs and regular archives";
        goto done;
    }

    if (!archive) printf("%lld:", (long long)st.st_size);
    CC_SHA256_CTX text;
    CC_SHA512_CTX tar;
    if (archive) CC_SHA512_Init(&tar);
    else CC_SHA256_Init(&text);
    unsigned char buf[65536];
    for (;;) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) {
            result.error = "failed reading a frozen input";
            goto done;
        }
        if (n == 0) break;
        result.size += (uint64_t)n;
        if (result.size > (uint64_t)st.st_size) {
            result.error = "input changed size during observation";
            goto done;
        }
        if (!archive && fwrite(buf, 1, (size_t)n, stdout) != (size_t)n) {
            result.error = "short observation";
            goto done;
        }
        if (archive) CC_SHA512_Update(&tar, buf, (CC_LONG)n);
        else CC_SHA256_Update(&text, buf, (CC_LONG)n);
    }
    if (result.size != (uint64_t)st.st_size) result.error = "input changed size during observation";
    if (archive) CC_SHA512_Final(result.bytes, &tar);
    else CC_SHA256_Final(result.bytes, &text);
done:
    if (fd >= 0 && close(fd) && !result.error) result.error = "failed closing a frozen input";
    return result;
}

enum { MAX_ARCHIVES = 128, MAX_LANES = 4, PARALLEL_BYTES = 256 * 1024 };

struct pending {
    char **paths;
    size_t count, lanes;
    struct digest *results;
};

static void read_lane(void *ptr, size_t lane) {
    const struct pending *work = ptr;
    for (size_t i = lane; i < work->count; i += work->lanes)
        work->results[i] = digest(work->paths[i], true);
}

static void emit(const struct digest *result) {
    if (result->error) fail(result->error);
    print_hex(result->bytes, CC_SHA512_DIGEST_LENGTH);
}

static void archives(char **paths, size_t count) {
    if (count > MAX_ARCHIVES) fail("too many archives");
    uint64_t bytes = 0;
    // Choose by bytes actually read. Small mirrors need no extra stats or threads.
    while (count && (bytes < PARALLEL_BYTES || count < 2)) {
        struct digest file = digest(*paths++, true);
        emit(&file);
        bytes += file.size;
        count--;
    }
    if (!count) return;

    struct digest results[MAX_ARCHIVES];
    struct pending work = {paths, count, count < MAX_LANES ? count : MAX_LANES, results};
    dispatch_apply_f(work.lanes, dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), &work, read_lane);
    // After the synchronous join, report failures and hashes in original argument order.
    for (size_t i = 0; i < count; i++) emit(&results[i]);
}

static void private_dir(const char *path) {
    struct stat st;
    char resolved[PATH_MAX];
    if (!realpath(path, resolved) || strcmp(path, resolved) || lstat(path, &st) ||
        !S_ISDIR(st.st_mode) || st.st_uid != geteuid() || (st.st_mode & 0777) != 0700)
        fail("CLOT_ROOTS must name a private, absolute, owner-only directory");
}

static void observe(int argc, char **argv) {
    if (*argv[2]) private_dir(argv[2]);
    unsigned char hash[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_CTX key;
    CC_SHA256_Init(&key);
    for (int i = 3; i <= 4; i++)
        CC_SHA256_Update(&key, argv[i], (CC_LONG)strlen(argv[i]) + 1);
    unsigned char files[3][CC_SHA256_DIGEST_LENGTH];
    for (int i = 5; i <= 7; i++) {
        struct digest file = digest(argv[i], false);
        if (file.error) fail(file.error);
        memcpy(files[i - 5], file.bytes, CC_SHA256_DIGEST_LENGTH);
        CC_SHA256_Update(&key, files[i - 5], CC_SHA256_DIGEST_LENGTH);
    }
    for (int i = 0; i < 3; i++) print_hex(files[i], CC_SHA256_DIGEST_LENGTH);
    CC_SHA256_Final(hash, &key);
    print_hex(hash, CC_SHA256_DIGEST_LENGTH);
    archives(argv + 8, (size_t)argc - 8);
}

static bool points_to(const char *path, const char *wanted) {
    char buf[PATH_MAX];
    ssize_t n = readlink(path, buf, sizeof buf);
    return n > 0 && n < (ssize_t)sizeof buf && (size_t)n == strlen(wanted) && !memcmp(buf, wanted, n);
}

/* Nix 2.36 LocalStore::addIndirectRoot names this one symlink by the absolute anchor path. */
static bool registered(const char *state, const char *anchor, const char *tree, char root[PATH_MAX]) {
    static const char alphabet[] = "0123456789abcdfghijklmnpqrsvwxyz";
    unsigned char hash[CC_SHA1_DIGEST_LENGTH + 1] = {0};
    CC_SHA1(anchor, (CC_LONG)strlen(anchor), hash);
    char name[33] = {0};
    for (unsigned i = 0; i < 32; i++) {
        unsigned p = 5 * (31 - i);
        unsigned word = hash[p / 8] | (hash[p / 8 + 1] << 8);
        name[i] = alphabet[(word >> (p % 8)) & 31];
    }
    int n = snprintf(root, PATH_MAX, "%s/gcroots/auto/%s", state, name);
    return n > 0 && (size_t)n < PATH_MAX && points_to(root, anchor) &&
           points_to(anchor, tree) && access(tree, F_OK) == 0;
}

static bool attach(const char *state, const char *anchor, const char *tree, const char *dest, char root[PATH_MAX]) {
    if (!registered(state, anchor, tree, root)) return false;
    if (*dest == '\0') return true;
    if (linkat(AT_FDCWD, anchor, AT_FDCWD, dest, 0) && errno != EEXIST) return false;
    struct stat a, b;
    return !lstat(anchor, &a) && !lstat(dest, &b) && S_ISLNK(b.st_mode) &&
           a.st_dev == b.st_dev && a.st_ino == b.st_ino && a.st_nlink >= 2 &&
           registered(state, anchor, tree, root) && points_to(dest, tree);
}

int main(int argc, char **argv) {
    if (argc >= 8 && !strcmp(argv[1], "observe")) {
        observe(argc, argv);
    } else if (argc == 6 && !strcmp(argv[1], "attach")) {
        char root[PATH_MAX];
        puts(attach(argv[2], argv[3], argv[4], argv[5], root) ? root : "miss");
    } else if (argc == 3 && !strcmp(argv[1], "private")) {
        private_dir(argv[2]);
    } else {
        fail("invalid host operation");
    }
    return 0;
}
