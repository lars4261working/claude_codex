"""Common jobs through image FIFO, real HTTP/SSE and controller boundaries."""

import json
import tempfile
import threading
import time
import unittest
import shutil
import subprocess
import urllib.error
from unittest import mock
from pathlib import Path

from ccb import imagejobs
from ccb.jobs.manager import JobManager, ResourceLease, child_job
from ccb.jobs.records import CleanupReport
from tests.harness_entrypoints import (_run_http, fixture, _process, _stop_process,
                                       _api, Events, _wait, ROOT)
from tests.test_job_runtime import eventually


class ImageAdapterTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ccb-image-adapter-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = JobManager(self.root, mode="enforce", cleanup_deadline=.05)
        self.facade = imagejobs.ImageJobManager()
        self.addCleanup(self.manager.shutdown, 2)
        self.addCleanup(self.facade.shutdown, 2)
        self.owner = self.manager.owner("conversation", "turn")
        self.output = self.root / "output.png"
        self.output.write_bytes(b"fixture")

    def submit(self, runner, **kwargs):
        return self.facade.submit(mode="generate", prompt="private image prompt",
                                  runner=runner, job_manager=self.manager,
                                  job_owner=self.owner, **kwargs)

    def test_image_holds_fifo_after_runner_returns_until_child_releases(self):
        release = threading.Event()
        self.addCleanup(release.set)
        started = []
        updates = []
        def first(cancel, progress):
            with child_job("image_process") as child:
                child.attach(ResourceLease("pipe", lambda: CleanupReport(
                    "pipe", pipes_drained=release.is_set(), acquired=True)))
                progress(1, 2, .1)
            return self.output, None
        first_job = self.submit(first, on_update=updates.append)
        second_job = self.submit(lambda c, p: (started.append(2) or self.output, None))
        eventually(lambda: self.facade.get(first_job.id).state == "cleanup_failed")
        self.assertEqual(self.facade.get(second_job.id).state, "queued")
        self.assertEqual(started, [])
        self.assertNotIn("succeeded", [row.state for row in updates])
        release.set()
        self.assertEqual(self.facade.wait(first_job.id, 2).state, "succeeded")
        self.assertEqual(self.facade.wait(second_job.id, 2).state, "succeeded")
        common = self.manager.get(self.owner, first_job.id)
        self.assertEqual(common.state, "succeeded")
        self.assertTrue(common.cleanup.released)
        self.assertNotIn("private image prompt", json.dumps(common.as_dict()))

    def test_cancel_routes_and_shutdown_do_not_release_unclean_lane(self):
        release, entered = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def first(cancel, progress):
            entered.set()
            release.wait()
            return self.output, None
        first_job = self.submit(first)
        entered.wait(1)
        effects = []
        second_job = self.submit(lambda c, p: (effects.append(1) or self.output, None))
        self.assertTrue(self.manager.cancel(self.owner, second_job.id))
        self.assertEqual(self.facade.wait(second_job.id, 2).state, "cancelled")
        self.assertEqual(effects, [])
        self.assertTrue(self.facade.cancel(first_job.id))
        self.assertFalse(self.facade.shutdown(.03))
        self.assertNotIn(self.facade.get(first_job.id).state, imagejobs.TERMINAL_STATES)
        self.assertFalse(self.manager.shutdown(.03))
        release.set()
        self.assertEqual(self.facade.wait(first_job.id, 2).state, "cancelled")
        self.assertTrue(self.facade.shutdown(2))
        self.assertTrue(self.manager.shutdown(2))

    def test_runner_exception_and_missing_output_settle_failed_once(self):
        def fail(c, p):
            raise ValueError("injected")
        updates = []
        first_job = self.submit(fail, on_update=updates.append)
        self.assertEqual(self.facade.wait(first_job.id, 2).state, "failed")
        eventually(lambda: sum(row.state == "failed" for row in updates) == 1)
        second_job = self.submit(lambda c, p: (None, None))
        self.assertEqual(self.facade.wait(second_job.id, 2).state, "failed")
        self.assertTrue(self.manager.get(self.owner, second_job.id).cleanup.released)


class JobEntrypointTest(unittest.TestCase):
    def test_tui_quit_keeps_control_and_persistence_pending_until_release(self):
        from ccb.chat.controller import TuiController
        from ccb.config import Project
        from tests.fake_backend import make_fake
        release, returned = threading.Event(), threading.Event()
        with tempfile.TemporaryDirectory(prefix="ccb-job-tui-") as temporary:
            project = Project(Path(temporary))
            project.update_config({"job_runtime_mode": "enforce", "auto_compact": False})
            class Backend(make_fake(reply="result")):
                def run(self, *args):
                    with child_job("detached") as child:
                        child.attach(ResourceLease("resource", lambda: CleanupReport(
                            "resource", handles_released=release.is_set())))
                    result = super().run(*args)
                    returned.set()
                    return result
            with mock.patch("ccb.chat.engine.BACKEND_CLASSES", {"claude": Backend}):
                ctl = TuiController(project)
                ctl.mode = "claude"
                try:
                    self.assertTrue(ctl.submit("test shutdown"))
                    self.assertTrue(returned.wait(2))
                    before = ctl.progress_updated_at
                    ctl._emit({"type": "job_status", "payload": "controller heartbeat"})
                    self.assertEqual(ctl.progress_updated_at, before)
                    ctl.request_quit()
                    time.sleep(.1)
                    self.assertFalse(ctl.should_quit)
                    self.assertTrue(ctl.busy)
                    self.assertEqual(ctl.conv.messages[-1]["role"], "user")
                    self.assertFalse(ctl.submit("must not start while draining"))
                    ctl.handle_input("/jobs")
                    self.assertTrue(any(kind == "info" for kind, _ in ctl.view_requests))
                    release.set()
                    eventually(lambda: ctl.should_quit and not ctl.busy)
                    self.assertFalse(ctl.conv.messages[-1]["ok"])
                    self.assertEqual(ctl.conv.messages[-1]["outcome"], "stopped")
                finally:
                    release.set()
                    ctl.jobs.shutdown(2)

    def test_cli_override_http_owner_scope_and_sse_share_one_runtime(self):
        with fixture("cancel") as ctx:
            ctx["cli_args"] = ["--job-runtime", "enforce"]
            original_config = (ctx["workspace"] / ".ai-shared/config.json").read_bytes()
            proc, base, log = _process(ctx)
            events = None
            try:
                initial = _api(base, "/api/jobs")
                self.assertEqual(initial["mode"], "enforce")
                self.assertEqual(initial["snapshot"], [])
                events = Events(base)
                _api(base, "/api/send", {"backend": "qwen", "text": ctx["question"]})
                _wait(lambda: (ctx["workspace"] / "started").exists())
                jobs = _api(base, "/api/jobs")["snapshot"]
                shell = next(row for row in jobs if row["kind"] == "shell")
                before = time.monotonic()
                ack = _api(base, "/api/jobs/" + shell["id"] + "/cancel", {"owner": "forged"})
                self.assertTrue(ack["accepted"])
                self.assertLess(time.monotonic() - before, .5)
                _wait(lambda: not _api(base, "/api/state")["busy"])
                self.assertFalse((ctx["workspace"] / "late").exists())
                _wait(lambda: any(e.get("type") == "job_event" for _, e in events.rows))
                old_id = shell["id"]
                _api(base, "/api/new", {})
                self.assertEqual(_api(base, "/api/jobs")["snapshot"], [])
                for path, body in (("/api/jobs/" + old_id, None),
                                   ("/api/jobs/" + old_id + "/cancel", {})):
                    try:
                        _api(base, path, body)
                    except urllib.error.HTTPError as exc:
                        self.assertEqual(exc.code, 404)
                        exc.close()
                    else:
                        self.fail("a different conversation exposed the old job")
                self.assertEqual((ctx["workspace"] / ".ai-shared/config.json").read_bytes(),
                                 original_config)
            finally:
                if events:
                    events.close()
                _stop_process(proc)
                log.close()

    def test_enforce_real_entrypoints_and_persisted_cleanup_receipts(self):
        for case, producer in (("cancel", "shell"), ("test-repair", "tests"),
                               ("image", "image_process"), ("read", "turn")):
            with self.subTest(case=case), fixture(case) as ctx:
                ctx["cfg"]["job_runtime_mode"] = "enforce"
                (ctx["workspace"] / ".ai-shared/config.json").write_text(json.dumps(ctx["cfg"]))
                checks, _, _ = _run_http(ctx, case)
                self.assertTrue(all(checks.values()), checks)
                paths = list((ctx["workspace"] / ".ai-shared/jobs-v1").glob("*.json"))
                self.assertEqual(len(paths), 1)
                records = json.loads(paths[0].read_text())["records"]
                selected = [row for row in records if row["kind"] == producer]
                self.assertTrue(selected, records)
                self.assertTrue(all(row["resource"] == "released" for row in selected))
                self.assertTrue(all(row["cleanup"]["released"] for row in selected))
                if case == "cancel":
                    self.assertEqual(selected[-1]["state"], "cancelled")
                self.assertNotIn("private image prompt", paths[0].read_text())


@unittest.skipUnless(shutil.which("node"), "Node.js renderer gate")
class JobRendererTest(unittest.TestCase):
    def test_owner_revision_cancel_ack_and_input_survive_updates(self):
        html = (ROOT / "ccb/chat/static/index.html").read_text()
        start = html.index("function renderRuntimeJobs(")
        source = html[start:html.index("// ---------------- API", start)]
        prelude = r'''
class Element {
 constructor() { this.children=[]; this.classList={toggle(){}}; }
 replaceChildren() { this.children=[]; }
 appendChild(child) { this.children.push(child); }
}
const tray=new Element();
const input={value:"未送出的問題"};
const document={createElement:()=>new Element()};
const $=id=>id==="runtimeJobs"?tray:input;
const currentId="own";
const runtimeJobs=new Map();
const calls=[]; const busy=[];
const api=async(path,body)=>{calls.push({path,body});return {accepted:true};};
const setBusy=(on,label)=>busy.push({on,label});
'''
        exercise = r'''
(async()=>{
 const job={id:"job-a",schema_version:1,owner:{conversation:"own"},kind:"shell",
            state:"running",revision:2,submitted_at:1,cancel_requested_at:null};
 renderRuntimeJobs([job,{...job,id:"foreign",owner:{conversation:"other"}}]);
 await tray.children[0].children[1].onclick();
 const ack=tray.children[0].children[1].textContent;
 renderRuntimeJobs([{...job,state:"cleanup_failed",revision:3,cancel_requested_at:2}]);
 renderRuntimeJobs([{...job,state:"succeeded",revision:1}]);
 const state=runtimeJobs.get("job-a").state;
 const text=tray.children[0].children[0].textContent;
 renderRuntimeJobs([],true);
 process.stdout.write(JSON.stringify({calls,ack,state,text,busy,input:input.value,left:runtimeJobs.size}));
})().catch(e=>{console.error(e);process.exit(1)});
'''
        out = subprocess.run([shutil.which("node"), "-e", prelude + source + exercise],
                             check=True, capture_output=True, text=True, timeout=5)
        result = json.loads(out.stdout)
        self.assertEqual(result["calls"], [{"path": "/api/jobs/job-a/cancel", "body": {}}])
        self.assertEqual(result["ack"], "已要求取消")
        self.assertEqual(result["state"], "cleanup_failed")
        self.assertIn("清理未確認", result["text"])
        self.assertEqual(result["input"], "未送出的問題")
        self.assertEqual(result["left"], 0)
        self.assertTrue(all(item["on"] for item in result["busy"]))


if __name__ == "__main__":
    unittest.main()
