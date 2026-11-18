"""Writes that survive a power cut. A rename is only crash-safe if the data is on the disk before it and the folder entry is on the
disk after it; without both, a power cut can leave an empty file or lose the new name (ext4/SD cards reorder writes)."""
import os


def fsync_dir(path: str):
    """Push a folder's entries (a new name, a rename) to the disk. Never raises: not every filesystem allows it."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_atomic(path: str, text: str):
    """Replace `path` with `text`: write a temp file, sync it, rename it over the old one, sync the folder. The old file stays whole if
    anything fails; the temp file is removed."""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as fh:
            fh.write(text); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    fsync_dir(os.path.dirname(os.path.abspath(path)))
