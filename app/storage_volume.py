"""Filesystem guards shared by the recorder, decoder and backups."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat


class StorageVolumeError(RuntimeError):
    """The configured volume does not back the requested storage path."""


class StorageVolume:
    def __init__(self, mount=None, uuid=None):
        self.mount = Path(mount).resolve() if mount else None
        self.uuid = uuid
        if uuid and (not self.mount or Path(uuid).name != uuid or uuid in (".", "..")):
            raise ValueError("A storage UUID requires a mount point and a valid device UUID")

    def check(self, path):
        if self.mount is None:
            return None

        path = Path(path).resolve()
        if not path.is_relative_to(self.mount) or not self.mount.is_mount():
            raise StorageVolumeError(f"{path} requires mounted storage at {self.mount}")
        try:
            mount_device = self.mount.stat().st_dev
            if self.uuid:
                device = (Path("/dev/disk/by-uuid") / self.uuid).stat()
                if not stat.S_ISBLK(device.st_mode) or device.st_rdev != mount_device:
                    raise StorageVolumeError(f"Volume at {self.mount} does not match UUID {self.uuid}")
            ready_path = path
            while not ready_path.exists():
                ready_path = ready_path.parent
            if ready_path.stat().st_dev != mount_device:
                raise StorageVolumeError(f"{path} is on a different device from {self.mount}")
            return mount_device
        except OSError as exc:
            raise StorageVolumeError(f"Cannot verify storage at {self.mount}: {exc}") from exc

    def prepare(self, path):
        path = Path(path)
        self.check(path)
        path.mkdir(parents=True, exist_ok=True)
        self.check(path)
        return path

    @contextmanager
    def lock(self, path):
        """Serialize cooperating users and keep a normal unmount busy."""
        device = self.check(path)
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            if device is not None and os.fstat(directory).st_dev != device:
                raise StorageVolumeError(f"Storage changed while opening {path}")
            fcntl.flock(directory, fcntl.LOCK_EX)
            self.check(path)
            yield device
        finally:
            os.close(directory)
