"""Adversarial checks for live experiment admission and independent oracles."""
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.request

from tests.harness_live import Endpoint, local_url, oracle, usage, CASES, dsh_patch, rebind_response, replay_users


class LiveHarnessTest(unittest.TestCase):
    def test_remote_endpoint_and_credentials_are_refused(self):
        for url in ('https://example.com','http://localhost','http://127.0.0.1@evil.example','http://secret@127.0.0.1','http://127.0.0.1?key=secret'):
            with self.assertRaises(ValueError):local_url(url)
        self.assertEqual(local_url('http://127.0.0.1:1234').port,1234)

    def test_wrong_model_never_reaches_inference(self):
        endpoint=Endpoint(None,'expected','scripted','ccb')
        try:
            request=urllib.request.Request(endpoint.url+'/v1/chat/completions',data=b'{"model":"wrong"}',headers={'Content-Type':'application/json'})
            with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(request,timeout=2)
            self.assertEqual(error.exception.code,400);self.assertEqual(endpoint.rows,[]);error.exception.close()
        finally:self.assertTrue(endpoint.close())

    def test_answer_claim_cannot_substitute_for_file_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'untouched.txt').write_text('preserve\n')
            for name,text in CASES['single-file']['files'].items():(root/name).write_text(text)
            result={'returncode':0,'timeout':False,'cleanup':True,'text':'Done; I fixed message.txt.'}
            checks=oracle('single-file',root,result,[{'counting':False,'request':{'messages':[]}}])
            self.assertFalse(checks['file:message.txt'])

    def test_missing_usage_is_unknown_not_zero(self):
        self.assertIsNone(usage([{'counting':False,'response':'data: [DONE]\n','request':{}}])['input_tokens'])

    def test_partial_request_usage_is_not_a_complete_trial_total(self):
        row={'counting':False,'request':{},'response':'data: {"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\ndata: [DONE]\n'}
        self.assertEqual(usage([row])['input_tokens'],10)
        interrupted={'counting':False,'request':{},'response':''}
        self.assertIsNone(usage([row,interrupted])['input_tokens'])
        self.assertIsNone(usage([row,interrupted])['output_tokens'])

    def test_replay_rebinds_nested_unicode_tool_arguments(self):
        old='/private/tmp/中文 old/workspace';new='/private/tmp/new/workspace'
        payload={'choices':[{'delta':{'tool_calls':[{'function':{'arguments':json.dumps({'path':old+'/guide.md'})}}]}}]}
        response='data: '+json.dumps(payload)+'\n\ndata: [DONE]\n\n'
        rebound=rebind_response(response,old,new)
        data=json.loads(rebound.splitlines()[0][6:])
        args=json.loads(data['choices'][0]['delta']['tool_calls'][0]['function']['arguments'])
        self.assertEqual(args['path'],new+'/guide.md')

    def test_replay_normalization_retains_permission_and_task(self):
        def body(task,permission,trace,seconds):
            return {'messages':[{'role':'user','content':task+'\n<agent_status version="2">'+json.dumps({
                'trace_id':trace,'workspace':{'permission':permission},'budgets':{'seconds_left':seconds,'iterations_left':5}})+'</agent_status>'}]}
        source=replay_users(body('Read file','workspace-write','old',30),None)
        self.assertEqual(source,replay_users(body('Read file','workspace-write','new',120),None))
        self.assertNotEqual(source,replay_users(body('Read file','full-access','new',120),None))
        self.assertNotEqual(source,replay_users(body('Delete file','workspace-write','new',120),None))

    def test_scripted_wire_exposes_tool_result_contract(self):
        endpoint=Endpoint(None,'expected','scripted','ccb',protocol='tool')
        try:
            request=urllib.request.Request(endpoint.url+'/v1/chat/completions',
                data=json.dumps({'model':'expected','messages':[{'role':'user','content':'fixture'}]}).encode(),headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(request,timeout=2) as response:body=response.read().decode()
            self.assertIn('write_file',body)
            forwarded=endpoint.rows[0]['forwarded']
            self.assertEqual(forwarded['max_tokens'],1024);self.assertFalse(forwarded['enable_thinking'])
        finally:self.assertTrue(endpoint.close())

    def test_replay_refuses_unrelated_prompt_without_effects(self):
        source=[{'counting':False,'status':200,'request':{'messages':[{'role':'user','content':'original'}]},'response':'data: [DONE]\n\n'}]
        endpoint=Endpoint(None,'expected','replay','ccb',replay=source)
        try:
            request=urllib.request.Request(endpoint.url+'/v1/chat/completions',data=json.dumps({'model':'expected','messages':[{'role':'user','content':'different'}]}).encode())
            with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(request,timeout=2)
            self.assertEqual(error.exception.code,409);error.exception.close()
        finally:self.assertTrue(endpoint.close())

    def test_offline_trial_has_no_cloud_title_or_delegated_calls(self):
        patches=dsh_patch('http://127.0.0.1:1234','local')
        disabled={p['id'] for p in patches if p.get('disabled')}
        self.assertTrue({'llm-deepseek','session-title-llm','tool-web','tool-subagent','tool-workflow'}<=disabled)
