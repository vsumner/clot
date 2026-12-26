#define _DARWIN_C_SOURCE
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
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

static void digest(const char *file, bool archive, unsigned char *out) {
    int fd = open(file, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || (!archive && (st.st_mode & 0111)))
        fail("expected plain frozen inputs and regular archives");

    if (!archive) printf("%lld:", (long long)st.st_size);
    off_t length = 0;
    CC_SHA256_CTX text;
    CC_SHA512_CTX tar;
    if (archive) CC_SHA512_Init(&tar);
    else CC_SHA256_Init(&text);
    unsigned char buf[65536];
    for (;;) {
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) fail("failed reading a frozen input");
        if (n == 0) break;
        length += n;
        if (!archive && fwrite(buf, 1, (size_t)n, stdout) != (size_t)n) fail("short observation");
        if (archive) CC_SHA512_Update(&tar, buf, (CC_LONG)n);
        else CC_SHA256_Update(&text, buf, (CC_LONG)n);
    }
    if (length != st.st_size) fail("input changed size during observation");
    if (close(fd)) fail("failed closing a frozen input");
    if (archive) CC_SHA512_Final(out, &tar);
    else CC_SHA256_Final(out, &text);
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
    unsigned char hash[CC_SHA512_DIGEST_LENGTH];
    CC_SHA256_CTX key;
    CC_SHA256_Init(&key);
    for (int i = 3; i <= 4; i++)
        CC_SHA256_Update(&key, argv[i], (CC_LONG)strlen(argv[i]) + 1);
    unsigned char files[3][CC_SHA256_DIGEST_LENGTH];
    for (int i = 5; i <= 7; i++) {
        digest(argv[i], false, files[i - 5]);
        CC_SHA256_Update(&key, files[i - 5], CC_SHA256_DIGEST_LENGTH);
    }
    for (int i = 0; i < 3; i++) print_hex(files[i], CC_SHA256_DIGEST_LENGTH);
    CC_SHA256_Final(hash, &key);
    print_hex(hash, CC_SHA256_DIGEST_LENGTH);
    for (int i = 8; i < argc; i++) {
        digest(argv[i], true, hash);
        print_hex(hash, CC_SHA512_DIGEST_LENGTH);
    }
}

static bool points_to(const char *path, const char *wanted) {
    char buf[PATH_MAX];
    ssize_t n = readlink(path, buf, sizeof buf);
    return n > 0 && n < (ssize_t)sizeof buf && (size_t)n == strlen(wanted) && !memcmp(buf, wanted, n);
}

/* Nix 2.36 LocalStore::addIndirectRoot names this one symlink by the absolute anchor path. */
static bool registered(const char *state, const char *anchor, const char *tree) {
    static const char alphabet[] = "0123456789abcdfghijklmnpqrsvwxyz";
    unsigned char hash[CC_SHA1_DIGEST_LENGTH + 1] = {0};
    CC_SHA1(anchor, (CC_LONG)strlen(anchor), hash);
    char name[33] = {0};
    for (unsigned i = 0; i < 32; i++) {
        unsigned p = 5 * (31 - i);
        unsigned word = hash[p / 8] | (hash[p / 8 + 1] << 8);
        name[i] = alphabet[(word >> (p % 8)) & 31];
    }
    char root[PATH_MAX];
    int n = snprintf(root, sizeof root, "%s/gcroots/auto/%s", state, name);
    return n > 0 && (size_t)n < sizeof root && points_to(root, anchor) &&
           points_to(anchor, tree) && access(tree, F_OK) == 0;
}

static bool attach(const char *state, const char *anchor, const char *tree, const char *dest) {
    if (!registered(state, anchor, tree)) return false;
    if (*dest == '\0') return true;
    if (linkat(AT_FDCWD, anchor, AT_FDCWD, dest, 0) && errno != EEXIST) return false;
    struct stat a, b;
    return !lstat(anchor, &a) && !lstat(dest, &b) && S_ISLNK(b.st_mode) &&
           a.st_dev == b.st_dev && a.st_ino == b.st_ino && a.st_nlink >= 2 &&
           registered(state, anchor, tree) && points_to(dest, tree);
}

int main(int argc, char **argv) {
    if (argc >= 8 && !strcmp(argv[1], "observe")) {
        observe(argc, argv);
    } else if (argc == 6 && !strcmp(argv[1], "attach")) {
        puts(attach(argv[2], argv[3], argv[4], argv[5]) ? "retained" : "miss");
    } else if (argc == 3 && !strcmp(argv[1], "private")) {
        private_dir(argv[2]);
    } else if (argc == 3 && !strcmp(argv[1], "links")) {
        struct stat st;
        if (lstat(argv[2], &st) || !S_ISLNK(st.st_mode)) fail("invalid retained anchor");
        printf("%u\n", (unsigned)st.st_nlink);
    } else {
        fail("invalid host operation");
    }
    return 0;
}
