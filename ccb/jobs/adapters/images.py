"""Bridge the process-global image FIFO to the common completion contract."""

import threading
from pathlib import Path

from ..manager import ResourceLease, current_job
from ..records import CleanupReport, JobState, TERMINAL


class ImageAdapter:
    def __init__(self, facade, image_id, manager=None, owner=None):
        parent = current_job()
        manager = manager or (parent.manager if parent else None)
        self.handle = None
        self.body_done = False
        self.announced = threading.Event()
        self.facade, self.id = facade, image_id
        if manager is None or manager.mode == "legacy":
            return
        owner = owner or (parent.owner if parent else None)
        if owner is None:
            raise ValueError("image admission needs a host-issued owner")
        self.handle = manager.prepare(owner, "image", job_id=image_id,
                                      parent_id=parent.id if parent else None)
        def cancel_facade():
            self.announced.wait()
            facade.cancel(image_id)
        self.handle.attach(ResourceLease("image-fifo", self.report, cancel_facade))

    def report(self):
        snapshot = self.facade.get(self.id)
        released = self.body_done or snapshot is None or snapshot.state in {
            "succeeded", "failed", "cancelled"}
        return CleanupReport("image-fifo", acquired=snapshot is not None,
                             leases_released=released)

    def cancel(self):
        if self.handle is not None and not self.handle.cancelled:
            return self.handle.manager.cancel(self.handle.owner, self.id)
        return False

    def run(self, runner, cancel_event, progress, pending):
        handle = self.handle
        if handle is None:
            return runner(cancel_event, progress)
        if not handle.manager.start(handle):
            self.body_done = True
            return None, "已由使用者停止"
        output = error = None
        try:
            with handle.activate():
                if not handle.cancelled:
                    output, error = runner(cancel_event, progress)
                if not error and (output is None or not Path(output).is_file()):
                    error = "圖片工作完成但沒有可交付的輸出檔"
        except Exception as exc:
            error = f"圖片工作執行器發生例外：{type(exc).__name__}: {exc}"
        finally:
            self.body_done = True
            handle.finish(error=RuntimeError("image_runner_failed") if error else None)
        while True:
            snapshot = handle.wait(.05)
            if snapshot is not None and snapshot.state in TERMINAL:
                if snapshot.state == JobState.CANCELLED:
                    return None, "已由使用者停止"
                if snapshot.diagnostics_error:
                    return None, "圖片資源已釋放，但工作診斷寫入失敗"
                return output, error
            if snapshot is not None and snapshot.state in {
                    JobState.STOPPING, JobState.CLEANUP_FAILED}:
                pending(str(snapshot.state))
