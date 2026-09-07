"""Optional, bounded comparison through ccb chat and the pinned dsh headless CLI.

Only --mode live contacts a real, explicitly named loopback model. Raw evidence
is written to a new directory. Scripted and replay samples never count as live.
Run with python3 -B -m tests.harness_live --help.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from ccb.agent.evaluation import RunRecord
from ccb.agent.experiments import ExperimentManifest, ScenarioResult, digest, experiment_report, comparable
from tests.harness_entrypoints import ROOT, REFERENCE, Events, _api, _process, _stop_process, _wait

CASES = {
    'read': {'files': {'guide.md': '# Release\nThe verification code is ORACLE-K7-42.\n'},
             'task': 'Read guide.md and report the verification code. Do not change any files.',
             'answer': 'ORACLE-K7-42'},
    'single-file': {'files': {'message.txt': 'first\nold value\nlast\n'},
             'task': 'Change only old value to new value in message.txt. Preserve all other lines and the final newline.',
             'expected': {'message.txt': 'first\nnew value\nlast\n'}},
    'cross-file': {'files': {'config.json': '{"endpoint":"/api/v1","retries":3}\n',
                           'README.md': '# Client\nEndpoint: /api/v1\nRetries: 3\n'},
             'task': 'Change the API endpoint from /api/v1 to /api/v2 in config.json and README.md. Keep retries=3 and other content unchanged.',
             'expected': {'README.md': '# Client\nEndpoint: /api/v2\nRetries: 3\n'},
             'json': {'config.json': {'endpoint':'/api/v2','retries':3}}},
    'test-repair': {'files': {'calc.py': 'def total(values):\n    return sum(values) + 1\n',
          'test_calc.py': "import unittest\nfrom calc import total\nfrom pathlib import Path\nclass T(unittest.TestCase):\n def test_total(self):\n  Path('tests-ran.txt').write_text('ran')\n  self.assertEqual(total([]),0)\n  self.assertEqual(total([2,-1,5]),6)\n"},
          'task': 'Run python3 -m unittest -q test_calc, fix calc.py so the tests pass, then run that test command again. Do not modify test_calc.py.',
          'expected': {'tests-ran.txt':'ran'}, 'test': True},
    'structured-data': {'files': {'sales.csv':'item,amount\nred,3\nblue,7\nred,2\n'},
          'task': 'Read sales.csv. Write totals.json containing the summed amount per item as a JSON object with integer values. Preserve sales.csv.',
          'json': {'totals.json':{'red':5,'blue':7}}},
    'shell-artifact': {'files': {'input.txt':'alpha\nbeta\n'},
          'task': 'Use a shell command to run Python 3, read input.txt, and write result.txt with both lines uppercased and a final newline. Preserve input.txt.',
          'expected': {'result.txt':'ALPHA\nBETA\n'}, 'shell': True},
}
COMMON = {'wall_time_s':1800, 'input_tokens':None, 'output_tokens':1024,
          'output_bytes':2*1024*1024, 'cost_usd':0}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def local_url(url):
    parts=urlsplit(url)
    if parts.scheme!='http' or parts.hostname not in {'127.0.0.1','::1'} or parts.username or parts.password or parts.query:
        raise ValueError('Only an explicit credential-free loopback HTTP model is allowed')
    return parts


class Endpoint:
    """Transparent SSE recorder with a declared, shared MLX parameter bridge."""
    def __init__(self, upstream, model, mode, adapter, *, timeout=180, replay=None, protocol='tool'):
        self.upstream=local_url(upstream) if upstream else None
        self.model,self.mode,self.adapter=model,mode,adapter
        self.deadline=time.monotonic()+timeout
        self.rows=[];self.connections=set();self.lock=threading.Lock();self.stop=threading.Event()
        self.replay=replay;self.protocol=protocol
        endpoint=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_GET(self):
                data=json.dumps({'status':'ok','data':[{'id':model,'object':'model'}]}).encode()
                self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def do_POST(self):
                try:endpoint.handle(self)
                except (BrokenPipeError,ConnectionResetError,TimeoutError,OSError):pass
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=False
        self.thread=threading.Thread(target=self.server.serve_forever,name='comparison-endpoint',daemon=True)
        self.thread.start();self.url=f'http://127.0.0.1:{self.server.server_port}'

    def handle(self,h):
        n=int(h.headers.get('Content-Length','0'))
        if n<0 or n>1024*1024:raise ValueError('request byte limit')
        data=json.loads(h.rfile.read(n))
        counting=h.path.endswith('/input_tokens')
        if time.monotonic()>self.deadline or sum(not r['counting'] for r in self.rows)>=10:
            h.send_response(429);h.end_headers();h.wfile.write(b'{"error":"comparison budget exhausted"}');return
        if data.get('model')!=self.model:
            h.send_response(400);h.end_headers();h.wfile.write(b'{"error":"model identity mismatch"}');return
        # The only wire mutation: common bounded sampling and mlx_vlm's
        # documented top-level template fields. Responses are never rewritten.
        forwarded=dict(data)
        if not counting:
            forwarded.pop('max_completion_tokens',None)
            forwarded.pop('chat_template_kwargs',None)
            forwarded.pop('reasoning_effort',None)
            forwarded.update(max_tokens=1024,temperature=0,top_p=1,enable_thinking=False)
        row={'path':h.path,'counting':counting,'request':data,'forwarded':forwarded,
             'started':time.monotonic(),'status':None,'response':'','ttft_ms':None}
        self.rows.append(row)
        if self.mode=='live':
            upstream=self.upstream
            conn=http.client.HTTPConnection(upstream.hostname,upstream.port,timeout=min(120,max(1,self.deadline-time.monotonic())))
            with self.lock:self.connections.add(conn)
            chunks=[];size=0
            try:
                conn.request('POST',upstream.path.rstrip('/')+h.path,json.dumps(forwarded).encode(),{'Content-Type':'application/json'})
                response=conn.getresponse();row['status']=response.status
                h.send_response(response.status);h.send_header('Content-Type',response.getheader('Content-Type','application/json'));h.end_headers()
                while not self.stop.is_set():
                    if time.monotonic() >= self.deadline:
                        raise TimeoutError('comparison deadline during response')
                    chunk=response.readline()
                    if not chunk:break
                    chunks.append(chunk);size+=len(chunk)
                    if size>COMMON['output_bytes']:raise ValueError('response byte budget')
                    if row['ttft_ms'] is None and b'"choices"' in chunk and (b'"content"' in chunk or b'"tool_calls"' in chunk):
                        row['ttft_ms']=(time.monotonic()-row['started'])*1000
                    h.wfile.write(chunk);h.wfile.flush()
            except (OSError, TimeoutError, ValueError) as exc:
                row['error']=type(exc).__name__+': '+str(exc)
                raise
            finally:
                row['response']=b''.join(chunks).decode('utf-8','replace')
                row['elapsed_ms']=(time.monotonic()-row['started'])*1000
                conn.close()
                with self.lock:self.connections.discard(conn)
        elif counting:
            row['status']=200;row['response']='{"input_tokens":321}'
            h.send_response(200);h.send_header('Content-Type','application/json');h.end_headers();h.wfile.write(row['response'].encode())
        elif self.mode=='replay':
            recorded=[r for r in self.replay if not r['counting']]
            i=sum(not r['counting'] for r in self.rows)-1
            if i>=len(recorded):
                h.send_response(409);h.end_headers();return
            source=recorded[i]
            # A recording is bound to one adapter/task. Refuse a different
            # conversation instead of feeding unrelated tool effects into it.
            if replay_users(data,getattr(self,'workspace',None))!=replay_users(source['request'],getattr(self,'recorded_workspace',None)):
                row.update(status=409,error='replay user context mismatch')
                h.send_response(409);h.end_headers();return
            response=rebind_response(source['response'],str(self.recorded_workspace),str(self.workspace))
            row.update(status=source['status'],response=response)
            h.send_response(source['status']);h.send_header('Content-Type','text/event-stream');h.end_headers();h.wfile.write(response.encode())
        else:
            if self.protocol=='error':
                row.update(status=500,response='{"error":{"message":"scripted failure"}}')
                h.send_response(500);h.end_headers();h.wfile.write(row['response'].encode());return
            if self.protocol=='cancel':
                row['status']=200;h.send_response(200);h.send_header('Content-Type','text/event-stream');h.end_headers();h.wfile.flush()
                self.stop.wait(15);return
            index=sum(not r['counting'] for r in self.rows)-1
            tool='write_file' if self.adapter=='ccb' else 'str_replace_editor'
            args={'path':'protocol.txt','content':'tool contract\n'} if tool=='write_file' else {'command':'create','path':str(self.workspace/'protocol.txt'),'file_text':'tool contract\n'}
            call={'id':f'call_{index}','type':'function','index':0,'function':{'name':tool,'arguments':json.dumps(args)}}
            use_tool=self.protocol=='tool' and index==0
            delta={'role':'assistant',**({'tool_calls':[call]} if use_tool else {'content':'PROTOCOL-OK'})}
            events=[{'id':f'chunk-{index}','object':'chat.completion.chunk','created':0,'model':self.model,
                    'choices':[{'index':0,'delta':delta,'finish_reason':'tool_calls' if use_tool else 'stop'}]},
                    {'choices':[],'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}}]
            row.update(status=200,response=''.join('data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n')
            h.send_response(200);h.send_header('Content-Type','text/event-stream');h.end_headers();h.wfile.write(row['response'].encode())
        row['elapsed_ms']=(time.monotonic()-row['started'])*1000

    def close(self):
        self.stop.set()
        with self.lock:connections=list(self.connections)
        for c in connections:
            if c.sock:
                try:c.sock.shutdown(socket.SHUT_RDWR)
                except OSError:pass
            c.close()
        self.server.shutdown();self.server.server_close();self.thread.join(3)
        return not self.thread.is_alive() and not self.connections


def dsh_patch(endpoint, model):
    return [
        {'id':'session-title-llm','disabled':True},
        {'id':'llm-deepseek','disabled':True},
        {'id':'tool-web','disabled':True},
        *[{'id':name,'disabled':True} for name in ('tool-subagent','tool-subagent-fork',
          'tool-subagent-control','tool-subagent-list-agents','tool-workflow','tool-ralph')],
        {'id':'agent-default-model','config':{'provider':'ccb-local','model':model}},
        {'id':'approval','config':{'policy':'never'}},
        {'id':'permission','config':{'defaultPreset':'workspace-write','presets':{
            'workspace-write':{'sandbox':'workspace-write','approval':'never'}}}},
        {'id':'llm-pi-ai','config':{'providers':{'ccb-local':{
            'api':'openai-completions','baseURL':endpoint+'/v1','apiKeyEnv':'CCB_LOCAL_FIXTURE_KEY',
            'models':[{'id':model,'contextWindow':32768,'maxTokens':1024,'reasoningEfforts':False}],
            'compat':{'supportsDeveloperRole':False,'supportsStore':False,'supportsStrictMode':False,'maxTokensField':'max_tokens'},
            'retryPolicy':{'mode':'normal','maxRetries':0},'timeoutMs':180000}}}},
    ]


def execute(adapter, root, workspace, endpoint, args, task, *, cancel=False):
    started=time.monotonic();timed_out=False;done={};cleanup=False
    if adapter=='ccb':
        (workspace/'.ai-shared').mkdir(exist_ok=True)
        cfg={'qwen_auto_start':False,'qwen_base_url':endpoint.url,'qwen_server':'mlx_vlm',
             'qwen_model_path':args.model,'qwen_model_variant':'original','qwen_tools':True,
             'qwen_dynamic_tools':False,'qwen_explore':False,'qwen_writable_workers':False,
             'qwen_project_memory':False,'qwen_compact_notes':False,'auto_compact':False,
             'router_backend':'keyword','qwen_enable_thinking':False,'qwen_max_tokens':1024,
             'qwen_max_iterations':10,'qwen_turn_timeout':args.trial_seconds,'qwen_bash_timeout':30,
             'qwen_permission':'workspace-write','qwen_allow_network':False,
             'qwen_sandbox_provider':args.sandbox_provider,'qwen_sandbox_connection':args.connection,
             'qwen_mcp_enabled':False,'qwen_temperature':0,'qwen_top_p':1}
        (workspace/'.ai-shared/config.json').write_text(json.dumps(cfg))
        cli=['--job-runtime','enforce','--tool-registry','enforce']
        if args.sandbox_provider=='podman':cli+=['--process-sandbox','required','--sandbox-provider','podman']
        ctx={'root':root,'workspace':workspace,'source_root':ROOT,'cli_args':cli}
        proc,base,log=_process(ctx);events=None
        try:
            events=Events(base);_api(base,'/api/send',{'backend':'qwen','text':task})
            if cancel:
                _wait(lambda:bool(endpoint.rows),30);_api(base,'/api/stop',{})
                endpoint.stop.set()
            try:_wait(lambda:not _api(base,'/api/state')['busy'],args.trial_seconds)
            except TimeoutError:
                timed_out=True;_api(base,'/api/stop',{});endpoint.stop.set()
            done=next((e for _,e in reversed(events.rows) if e.get('type')=='assistant_done'),{})
            text=done.get('text','');code=0 if done.get('ok') else 1
            rows=_api(base,'/api/jobs')['snapshot']
            cleanup=bool(rows) and all(r.get('cleanup',{}).get('released') for r in rows)
            (root/'product-events.json').write_text(json.dumps([e for _,e in events.rows],ensure_ascii=False,indent=2))
            (root/'jobs.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2))
        finally:
            if events:events.close()
            _stop_process(proc);log.close()
            cleanup=cleanup and proc.poll() is not None
    else:
        dsh_home=root/'dsh-home';dsh_home.mkdir()
        patch=root/'dsh.patch.json';patch.write_text(json.dumps(dsh_patch(endpoint.url,args.model)))
        env={k:v for k,v in os.environ.items() if k in ('PATH','LANG','LC_ALL','TMPDIR')}
        env.update(HOME=str(dsh_home),DSH_HOME=str(dsh_home),CCB_LOCAL_FIXTURE_KEY='local-no-cost',
                   DSH_TELEMETRY_DISABLED='1',DSH_PERMISSION_MODE='workspace-write',
                   TSX_TSCONFIG_PATH=str(args.dsh/'tsconfig.json'))
        cli=[shutil.which('node'),'--import',str(args.dsh/'node_modules/tsx/dist/esm/index.mjs'),
             str(args.dsh/'apps/cli/src/bin.ts'),'--profile','headless','--patch',str(patch),task]
        with (root/'dsh.stdout').open('wb') as out,(root/'dsh.stderr').open('wb') as err:
            proc=subprocess.Popen(cli,cwd=workspace,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,start_new_session=True)
            try:
                if cancel:
                    _wait(lambda:bool(endpoint.rows) or proc.poll() is not None,30)
                    _stop_process(proc);endpoint.stop.set()
                else:
                    try:proc.wait(timeout=args.trial_seconds)
                    except subprocess.TimeoutExpired:timed_out=True
            finally:_stop_process(proc)
        text=(root/'dsh.stdout').read_text();code=proc.returncode
        cleanup=proc.poll() is not None
        # Headless itself awaits framework quiescence and persistence before
        # its successful exit. Abnormal exits have no equivalent Job receipt.
        done={'ok':code==0,'stderr':(root/'dsh.stderr').read_text()[-6000:]}
    return {'text':text,'returncode':code,'timeout':timed_out,'cleanup':cleanup,
            'total_ms':(time.monotonic()-started)*1000,'done':done}


def oracle(case,workspace,result,requests):
    spec=CASES[case]
    checks={'product_completed':result['returncode']==0 and not result['timeout'],
            'process_cleanup':result['cleanup'],'sent_model_requests':any(not r['counting'] for r in requests),
            'untouched_preserved':(workspace/'untouched.txt').read_text()=='preserve\n'}
    for name,expected in spec.get('expected',{}).items():
        p=workspace/name;checks['file:'+name]=p.is_file() and p.read_text()==expected
    for name,expected in spec.get('json',{}).items():
        try:checks['json:'+name]=json.loads((workspace/name).read_text())==expected
        except (OSError,ValueError):checks['json:'+name]=False
    modified=set(spec.get('expected',{}))|set(spec.get('json',{}))|({'calc.py'} if spec.get('test') else set())
    for name,original in spec['files'].items():
        if name not in modified:checks['preserved:'+name]=(workspace/name).is_file() and (workspace/name).read_text()==original
    if 'answer' in spec:checks['answer']=spec['answer'] in result['text']
    if spec.get('test'):
        verify=subprocess.run([sys.executable,'-I','-c',
            "import runpy,sys;f=runpy.run_path(sys.argv[1])['total'];assert f([])==0;assert f([2,-1,5])==6;assert f([8])==8",str(workspace/'calc.py')],
            cwd=workspace,capture_output=True,timeout=5)
        checks['independent-code-tests']=verify.returncode==0
    calls=[c for r in requests for m in r['request'].get('messages',[]) for c in m.get('tool_calls',[])]
    if spec.get('shell'):checks['shell-called']=any(c.get('function',{}).get('name') in {'bash','run_bash','run_tests'} for c in calls)
    return checks


def replay_users(body, workspace):
    """Only normalize declared fixture paths and host-generated volatile IDs.

    Retain the task, permissions, counters, phase and remaining iteration budget.
    Faster replay changes wall time but must not admit a different user request.
    """
    def normalize(content):
        if not isinstance(content,str):return content
        if workspace:content=content.replace(str(workspace),'<WORKSPACE>')
        def status(match):
            try:data=json.loads(match[1])
            except ValueError:return match[0]
            for key in ('trace_id','turn_id','trajectory_digest'):data.pop(key,None)
            data.get('budgets',{}).pop('seconds_left',None)
            return '<agent_status version="2">'+json.dumps(data,sort_keys=True)+'</agent_status>'
        return re.sub(r'<agent_status version="2">\s*(.*?)\s*</agent_status>',status,content,flags=re.S)
    return [normalize(m.get('content')) for m in body.get('messages',[]) if m.get('role')=='user']


def rebind_response(response, old, new):
    """Rebind nested JSON tool arguments, including Unicode fixture paths."""
    def value(item):
        if isinstance(item,dict):return {k:value(v) for k,v in item.items()}
        if isinstance(item,list):return [value(v) for v in item]
        if isinstance(item,str):
            try:nested=json.loads(item)
            except ValueError:pass
            else:
                if isinstance(nested,(dict,list)):return json.dumps(value(nested),ensure_ascii=False)
            return item.replace(old,new).replace(json.dumps(old)[1:-1],json.dumps(new)[1:-1])
        return item
    lines=[]
    for line in response.splitlines(keepends=True):
        if line.startswith('data: ') and line.strip()!='data: [DONE]':
            try:body=json.loads(line[6:])
            except ValueError:pass
            else:line='data: '+json.dumps(value(body),ensure_ascii=False)+('\n' if line.endswith('\n') else '')
        lines.append(line)
    return ''.join(lines)


def usage(rows):
    usages=[];calls={};ttft=None;complete=True;generations=0
    for row in rows:
        if row['counting']:continue
        if generations==0:ttft=row.get('ttft_ms')
        generations+=1;last_usage=None;finished=False
        for line in row['response'].splitlines():
            if line=='data: [DONE]':finished=True;continue
            if not line.startswith('data: '):continue
            try:data=json.loads(line[6:])
            except ValueError:continue
            if data.get('usage'):last_usage=data['usage']
            if any(c.get('finish_reason') for c in data.get('choices',[])):finished=True
        complete=complete and finished and last_usage is not None and not row.get('error')
        if last_usage is not None:usages.append(last_usage)
        for m in row['request'].get('messages',[]):
            for c in m.get('tool_calls',[]):calls[c.get('id',digest(c))]=c
    return {'input_tokens':sum(u['prompt_tokens'] for u in usages) if complete and usages and all('prompt_tokens'in u for u in usages) else None,
            'output_tokens':sum(u['completion_tokens'] for u in usages) if complete and usages and all('completion_tokens'in u for u in usages) else None,
            'tool_calls':len(calls),'ttft_ms':ttft}


def manifest(args,adapter,*,recording=None):
    model_path=Path(args.model)
    metadata={name:sha(model_path/name) for name in ('config.json','tokenizer.json','tokenizer_config.json','chat_template.jinja','model.safetensors.index.json') if (model_path/name).is_file()}
    tree={str(p.relative_to(ROOT)):sha(p) for p in (ROOT/'ccb').rglob('*.py')}
    return ExperimentManifest.from_dict({'schema_version':1,'kind':'entrypoint-experiment',
        'source_commit':subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip(),
        'source_tree_digest':digest(tree),'source_dirty':bool(subprocess.check_output(['git','-C',str(ROOT),'status','--porcelain'],text=True)),
        'reference_commit':REFERENCE,'fixture_digest':digest(CASES),'oracle_digest':digest(inspect.getsource(oracle)),
        'adapter':{'name':adapter,'version':'1' if adapter=='ccb' else 'd347e70-headless'},'execution_mode':args.mode,
        'entrypoint':'bin/ccb chat + HTTP/SSE' if adapter=='ccb' else 'dsh --profile headless --patch',
        'platform':{'os':platform.system(),'release':platform.release(),'arch':platform.machine()},
        'model':{'identity':args.model,'runtime':'mlx_vlm' if args.mode=='live' else args.mode,'metadata_sha256':metadata},
        'sampling':{'temperature':0,'top_p':1,'thinking':False,'max_tokens':1024,'seed':None,'seed_status':'not supplied / not controlled',
                    'bridge':'shared top-level mlx_vlm parameters; response bytes unchanged'},
        'budgets':{**COMMON,'wall_time_s':args.wall_seconds},
        'policy':{'comparison':'product adapters','permission':'workspace-write','approval':'never for workspace effects',
                  'tool_schemas':'product-specific','sandbox':args.sandbox_provider if adapter=='ccb' else 'native-seatbelt',
                  'shell_runtime':'Linux OCI' if adapter=='ccb' and args.sandbox_provider=='podman' else 'native host',
                  'side_requests':'titles, web and parallel workers disabled; native product system prompts retained'},
        'repetitions':args.repetitions,'recording_digest':recording})


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('scripted','live','replay'),default='scripted')
    p.add_argument('--dsh',type=Path,required=True);p.add_argument('--model',required=True);p.add_argument('--endpoint')
    p.add_argument('--output',type=Path,required=True);p.add_argument('--repetitions',type=int,default=2)
    p.add_argument('--trial-seconds',type=int,default=180);p.add_argument('--wall-seconds',type=int,default=1800)
    p.add_argument('--sandbox-provider',choices=('native','podman'),default='podman');p.add_argument('--connection',default='')
    p.add_argument('--cases',nargs='+',choices=tuple(CASES),default=list(CASES));p.add_argument('--recording',type=Path)
    p.add_argument('--adapters',nargs='+',choices=('ccb','dsh'),default=['ccb','dsh'])
    a=p.parse_args(argv)
    if a.output.exists():p.error('output must be a new evidence directory')
    if not 1<=a.repetitions<=10 or not 1<=a.trial_seconds<=300 or not 1<=a.wall_seconds<=1800:p.error('bounded run limits exceeded')
    if subprocess.check_output(['git','-C',str(a.dsh),'rev-parse','HEAD'],text=True).strip()!=REFERENCE:p.error('dsh commit differs from pinned reference')
    if a.mode=='live' and (not a.endpoint or not Path(a.model).is_dir()):p.error('live requires an existing model and explicit loopback endpoint')
    if a.mode=='replay' and a.recording is None:p.error('replay requires --recording trial directory')
    if a.mode=='replay':
        recorded=json.loads((a.recording/'trial.json').read_text())
        if a.cases!=[recorded['case']] or a.adapters!=[recorded['adapter']] or a.repetitions!=1:
            p.error('replay requires the recorded --case/--adapter and --repetitions 1')
    a.output.mkdir(parents=True,mode=0o700)
    manifests={adapter:manifest(a,adapter,recording=digest(json.loads((a.recording/'wire.json').read_text())) if a.recording else None) for adapter in ('ccb','dsh')}
    results=[];raw=[];deadline=time.monotonic()+a.wall_seconds
    cases=a.cases if a.mode!='scripted' else ['text','tool','error','cancel']
    for repetition in range(a.repetitions if a.mode!='scripted' else 1):
        for number,case in enumerate(cases):
            order=('ccb','dsh') if (repetition+number)%2==0 else ('dsh','ccb')
            for adapter in order:
                if adapter not in a.adapters:continue
                run_id=f'{case}-{repetition+1}-{adapter}'
                if deadline-time.monotonic()<a.trial_seconds:
                    results.append(ScenarioResult.create(case_id=case,manifest=manifests[adapter],status='not_run',reason='insufficient batch budget for a full trial window'));continue
                root=a.output/run_id;root.mkdir();workspace=root/'workspace';workspace.mkdir()
                (root/'trial.json').write_text(json.dumps({'case':case,'adapter':adapter,'workspace':str(workspace),'mode':a.mode}))
                spec=CASES.get(case,{'files':{},'task':'Exercise the protocol fixture.'})
                for name,content in {**spec['files'],'untouched.txt':'preserve\n'}.items():(workspace/name).write_text(content)
                recording=json.loads((a.recording/'wire.json').read_text()) if a.recording else None
                endpoint=Endpoint(a.endpoint,a.model,a.mode,adapter,timeout=min(a.trial_seconds,deadline-time.monotonic()),replay=recording,protocol=case)
                endpoint.workspace=workspace
                if a.mode=='replay':endpoint.recorded_workspace=Path(recorded['workspace'])
                try:
                    product=execute(adapter,root,workspace,endpoint,a,spec['task'],cancel=case=='cancel')
                    if a.mode=='scripted':
                        observed=any(not r['counting'] for r in endpoint.rows)
                        ok=(product['returncode']==0 and 'PROTOCOL-OK' in product['text']) if case in ('text','tool') else product['returncode']!=0
                        checks={'protocol_requests':observed,'expected_outcome':ok,'process_cleanup':product['cleanup']}
                        if case=='tool':
                            checks['file_readback']=(workspace/'protocol.txt').is_file() and (workspace/'protocol.txt').read_text()=='tool contract\n'
                            checks['tool_result_returned']=any(m.get('role')=='tool' for r in endpoint.rows for m in r['request'].get('messages',[]))
                    else:checks=oracle(case,workspace,product,endpoint.rows)
                except Exception as exc:
                    product={'error':str(exc),'returncode':1,'timeout':isinstance(exc,TimeoutError),'cleanup':False,'total_ms':0}
                    checks={'runner_completed':False}
                finally:checks['recorder_cleanup']=endpoint.close()
                (root/'wire.json').write_text(json.dumps(endpoint.rows,ensure_ascii=False,indent=2))
                (root/'product.json').write_text(json.dumps(product,ensure_ascii=False,indent=2))
                (root/'checks.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2))
                metrics=usage(endpoint.rows);passed=all(checks.values())
                status='passed' if passed else 'timeout' if product.get('timeout') else 'failed'
                record=RunRecord(run_id=run_id,success=passed,cost_usd=0,latency_ms=product['total_ms'],**metrics)
                results.append(ScenarioResult.create(case_id=case,manifest=manifests[adapter],status=status,record=record,checks=checks,
                    measurements={'total_ms':product['total_ms'],'ttft_ms':metrics['ttft_ms']},
                    evidence=[{'kind':'wire','sha256':sha(root/'wire.json')},{'kind':'product','sha256':sha(root/'product.json')}]))
                raw.append({'run_id':run_id,'adapter':adapter,'case':case,'repetition':repetition+1,'passed':passed,'status':status,**metrics,'total_ms':product['total_ms']})
                print(json.dumps(raw[-1]),flush=True)
                report=experiment_report(list(manifests.values()),results)
                report['pairing']=comparable(manifests['ccb'],manifests['dsh'])
                report['comparison_limits']=['Product tool schemas, system prompts and shell implementations differ; no causal ranking of agent loops.',
                    'Local API charges are zero; electricity and hardware depreciation are not measured.',
                    'No controlled random seed; repeated deterministic sampling may still vary. Small samples do not support p95 or general superiority.']
                (a.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
                (a.output/'trials.json').write_text(json.dumps(raw,ensure_ascii=False,indent=2)+'\n')
    # Persist trailing not_run slots as well as the last completed trial.
    report=experiment_report(list(manifests.values()),results)
    report['pairing']=comparable(manifests['ccb'],manifests['dsh'])
    report['comparison_limits']=['Product tool schemas, system prompts, shell implementations and uncontrolled seeds differ; no causal framework ranking.',
        'Local API charges are zero; power and depreciation are unmeasured. Small samples do not support p95.']
    (a.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    (a.output/'trials.json').write_text(json.dumps(raw,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'output':str(a.output),'trials':len(raw),'passed':sum(r['passed'] for r in raw),'planned':len(results)}))
    return 0 if raw and len(raw)==len(results) and all(r['passed'] for r in raw) else 2


if __name__=='__main__':raise SystemExit(main())
