"""Drop socket creation and connections for the child and its descendants on native Linux x64."""
import ctypes as c
import errno
import os
import platform
import sys

if platform.machine() != "x86_64" or sys.platform != "linux" or len(sys.argv) < 2:
    raise SystemExit("requires a Linux x64 command")
try:
    lib = c.CDLL("libseccomp.so.2")
except OSError:
    lib = c.CDLL("/usr/lib/x86_64-linux-gnu/libseccomp.so.2")
lib.seccomp_init.argtypes = [c.c_uint32]
lib.seccomp_init.restype = c.c_void_p
lib.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
lib.seccomp_load.argtypes = [c.c_void_p]
lib.seccomp_release.argtypes = [c.c_void_p]
lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
context = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
if not context:
    raise SystemExit("no seccomp context")
for name in [b"socket", b"connect", b"sendto", b"sendmsg", b"sendmmsg", b"io_uring_setup"]:
    syscall = lib.seccomp_syscall_resolve_name(name)
    if syscall < 0 or lib.seccomp_rule_add(context, 0x00050000 | errno.EPERM, syscall, 0):
        raise SystemExit("failed to deny " + name.decode())
if lib.seccomp_load(context):
    raise SystemExit("network denial failed")
lib.seccomp_release(context)
os.execvp(sys.argv[1], sys.argv[1:])
