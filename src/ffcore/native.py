"""The compiled kernels of src/native, built on first use.

`library(name)` is the ctypes library of src/native/<name>.c: compiled with the system C compiler into a directory keyed by the digest of the source
and the compiler's flags (LFG_NATIVE_DIR, default ~/.cache/lfg-native), so a changed source is rebuilt and an unchanged one never is, written to a
temporary name and renamed so that a concurrent process never loads half a file. A missing compiler or a failed build raises RuntimeError that
names the cause: there is no fallback (numpy is required in the same way)."""
from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

__all__ = ["library", "CFLAGS"]

SOURCES = Path(__file__).resolve().parent.parent / "native"
CFLAGS = ("-O3", "-shared", "-fPIC", "-std=c11")
_LOADED: dict[str, ctypes.CDLL] = {}


def _directory() -> Path:
    return Path(os.environ.get("LFG_NATIVE_DIR") or Path.home() / ".cache" / "lfg-native")


def library(name: str) -> ctypes.CDLL:
    """The ctypes library of src/native/<name>.c, built if its digest has no library yet; the same object on every call."""
    got = _LOADED.get(name)
    if got is not None:
        return got
    source = SOURCES / (name + ".c")
    compiler = shutil.which(os.environ.get("CC", "cc"))
    if compiler is None:
        raise RuntimeError("native: no C compiler (cc) to build %s" % source)
    digest = hashlib.sha256(source.read_bytes() + " ".join(CFLAGS).encode()).hexdigest()[:16]
    target = _directory() / ("%s-%s.so" % (name, digest))
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".so", dir=target.parent)
        os.close(fd)
        built = subprocess.run([compiler, *CFLAGS, "-o", tmp, str(source), "-lm"], capture_output=True, text=True)
        if built.returncode != 0:
            os.unlink(tmp)
            raise RuntimeError("native: building %s failed: %s" % (source, built.stderr.strip()))
        os.replace(tmp, target)
    got = _LOADED[name] = ctypes.CDLL(str(target))
    return got


def _selftest() -> None:
    """library builds once per source digest, loads the same object again and names a missing source."""
    import tempfile as tf
    with tf.TemporaryDirectory(dir=Path.home() / ".cache") as scratch:
        os.environ["LFG_NATIVE_DIR"] = scratch
        _LOADED.pop("cover", None)
        first = library("cover")
        assert library("cover") is first and len(list(Path(scratch).glob("cover-*.so"))) == 1, "one build, one object"
        _LOADED.pop("cover", None)
        library("cover")
        assert len(list(Path(scratch).glob("cover-*.so"))) == 1, "a second process-local load reuses the built file"
        try:
            library("missing")
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("a missing source is an error")
        del os.environ["LFG_NATIVE_DIR"]
    print("ffcore.native self-test OK")


if __name__ == "__main__":
    _selftest()
