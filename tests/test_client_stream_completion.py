"""Regression from the live comparison: an EOF is not a model completion."""
import json
from unittest import mock

from ccb.agent.client import MlxClient, ClientError
from tests import test_agent_loop as fixtures


class StreamCompletionTest(fixtures.LoopTestBase):
    @staticmethod
    def handler(payload):
        def post(server):
            server.rfile.read(int(server.headers.get('Content-Length','0')))
            server.send_response(200);server.send_header('Content-Type','text/event-stream');server.end_headers()
            if payload is not None:
                server.wfile.write(('data: '+json.dumps(payload)+'\n\n').encode());server.wfile.flush()
        return post

    def test_empty_eof_is_not_a_successful_answer(self):
        with mock.patch.object(fixtures._ScriptedHandler,'do_POST',self.handler(None)):
            with self.assertRaisesRegex(ClientError,'完成標記'):
                MlxClient(self.base).stream([{'role':'user','content':'task'}])

    def test_partial_text_without_terminal_marker_fails(self):
        payload={'choices':[{'delta':{'content':'I will fix it'},'finish_reason':None}]}
        with mock.patch.object(fixtures._ScriptedHandler,'do_POST',self.handler(payload)):
            with self.assertRaisesRegex(ClientError,'完成標記'):
                MlxClient(self.base).stream([{'role':'user','content':'task'}])

    def test_incomplete_tool_stream_cannot_dispatch_effect(self):
        payload={'choices':[{'delta':{'tool_calls':[{'type':'function','id':'incomplete',
            'function':{'name':'write_file','arguments':json.dumps({'path':'must-not-exist','content':'bad'})}}]},'finish_reason':None}]}
        with mock.patch.object(fixtures._ScriptedHandler,'do_POST',self.handler(payload)):
            result=self.run_loop([fixtures.turn()],max_iterations=2)
        self.assertFalse(result.ok)
        self.assertIn('完成標記',result.error)
        self.assertFalse((self.root/'must-not-exist').exists())

    def test_explicit_finish_reason_without_done_is_supported(self):
        payload={'choices':[{'delta':{'content':'complete'},'finish_reason':'stop'}]}
        with mock.patch.object(fixtures._ScriptedHandler,'do_POST',self.handler(payload)):
            result=MlxClient(self.base).stream([{'role':'user','content':'task'}])
        self.assertEqual(result.text,'complete')

    def test_real_chat_entrypoint_persists_interrupted_turn_as_failed(self):
        from tests.harness_entrypoints import fixture, turn, Events, _api, _process, _stop_process, _wait
        with fixture('dispatch') as ctx:
            handler=ctx['handler'];original=handler.do_POST
            handler.script=[turn(text='I will read and fix the file.',tool_calls=[('read_file',{'path':'target.txt'})])]
            def post(server):
                if server.path.endswith('/chat/completions') and handler.script_pos>=1:
                    self.handler(None)(server)
                else:original(server)
            handler.do_POST=post
            ctx['cli_args']=['--job-runtime','enforce','--tool-registry','enforce']
            proc,base,log=_process(ctx);events=None
            try:
                events=Events(base);_api(base,'/api/send',{'backend':'qwen','text':'Fix target.txt.'})
                done=_wait(lambda:next((e for _,e in events.rows if e.get('type')=='assistant_done'),None),15)
                _wait(lambda:not _api(base,'/api/state')['busy'])
                self.assertFalse(done['ok']);self.assertIn('完成標記',done.get('error',''))
                self.assertEqual((ctx['workspace']/'target.txt').read_text(),'old\n')
                rows=_api(base,'/api/jobs')['snapshot']
                self.assertTrue(rows);self.assertTrue(all(r.get('cleanup',{}).get('released') for r in rows))
                messages=_api(base,'/api/state')['current']['messages']
                self.assertTrue(any('完成標記' in json.dumps(m,ensure_ascii=False) for m in messages))
            finally:
                if events:events.close()
                _stop_process(proc);log.close()
