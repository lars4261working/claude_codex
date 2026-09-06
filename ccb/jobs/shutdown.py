"""Keep the coordinator alive until its acquired resources are released."""

import time


def drain_shutdown(jobs=None, *, on_wait=None):
    from .. import imagejobs
    last_notice = 0.0
    while True:
        images_done = imagejobs.shutdown_default_manager(timeout=.1)
        jobs_done = jobs.shutdown(timeout=.1) if jobs is not None else True
        if images_done and jobs_done:
            return
        now = time.monotonic()
        if on_wait and now - last_notice >= 1:
            last_notice = now
            try:
                on_wait()
            except Exception:
                pass
        time.sleep(.05)
