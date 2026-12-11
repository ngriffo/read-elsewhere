"""Delivery concurrency and active-page guards; no Mail, SMTP, or network calls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import server
from delivery import DeliveryError


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setattr(server, 'get_preferences', lambda *a, **kw: {'configured': True})
    monkeypatch.setattr(server, 'deliver', MagicMock(return_value={'status': 'queued', 'message': 'Queued.'}))
    value = server.App(tmp_path / 'config')
    yield value
    value.close()


def wait_job(app, job_id):
    deadline = time.monotonic() + 3
    while app.jobs[job_id]['status'] == 'processing' and time.monotonic() < deadline:
        time.sleep(.005)
    assert app.jobs[job_id]['status'] == 'complete', app.jobs[job_id]
    return app.jobs[job_id]


def imported(app, automatic=False):
    job = app.job('Reading', text_data={'title': 'Reading', 'text': 'A paragraph of reading material, ready to send to a Kindle.'}, send_on_ready=automatic)
    wait_job(app, job)
    return app.get_book(job)


def test_concurrent_duplicate_requests_handoff_once_and_replay_result(app, monkeypatch):
    entry = imported(app)
    started, release = threading.Event(), threading.Event()
    def deliver(*args):
        started.set()
        assert release.wait(3)
        return {'status': 'accepted', 'message': 'Accepted.'}
    delivery = MagicMock(side_effect=deliver)
    monkeypatch.setattr(server, 'deliver', delivery)
    request = {'operation_id': 'test-operation-0001'}
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(app.send, entry, request)
        try:
            assert started.wait(3)
            duplicate = executor.submit(app.send, entry, request).result(timeout=3)
            assert duplicate['status'] == 'in_progress'
            delivery.assert_called_once()
        finally:
            release.set()
        completed = first.result(timeout=3)
    assert completed['status'] == 'accepted'
    assert app.send(entry, request) == completed
    delivery.assert_called_once()
    assert app.send(entry, {'operation_id': 'test-operation-0002'})['status'] == 'accepted'
    assert delivery.call_count == 2  # An explicit new send is still possible.


@pytest.mark.parametrize('failure,status', [
    (DeliveryError('Your mail provider rejected the login.'), 'error'),
    (DeliveryError('Delivery could not be confirmed. Check your Kindle to avoid duplicate copies.'), 'uncertain'),
    (TimeoutError('private transport detail'), 'uncertain'),
])
def test_failed_or_uncertain_operation_is_cached_without_resending(app, monkeypatch, failure, status):
    entry = imported(app)
    delivery = MagicMock(side_effect=failure)
    monkeypatch.setattr(server, 'deliver', delivery)
    request = {'operation_id': 'test-operation-0001'}
    result = app.send(entry, request)
    assert result['status'] == status and result['ok'] is False
    assert 'private transport detail' not in result['message']
    assert app.send(entry, request) == result
    delivery.assert_called_once()


def test_reusing_operation_for_different_edits_does_not_send(app):
    entry = imported(app)
    app.send(entry, {'operation_id': 'test-operation-0001', 'title': 'First title'})
    with pytest.raises(ValueError, match='different edits'):
        app.send(entry, {'operation_id': 'test-operation-0001', 'title': 'Changed title'})
    server.deliver.assert_called_once()


def test_preparation_never_sends_even_with_legacy_auto_setting(app):
    entry = imported(app, automatic=True)
    assert app.jobs[entry['book']['id']]['auto_send_requested'] is False
    server.deliver.assert_not_called()
    result = app.send(entry, {'operation_id': 'auto-' + entry['book']['id'], 'automatic': True})
    assert result['status'] == 'review_required'
    server.deliver.assert_not_called()
    assert app.send(entry, {'operation_id': 'reviewed-manual-001'})['status'] == 'queued'
    server.deliver.assert_called_once()


def test_automatic_review_gate_is_enforced_on_server(app):
    entry = imported(app, automatic=True)
    entry['book']['warnings'] = [{'code': 'epub_content', 'message': 'Illustration missing.'}]
    result = app.send(entry, {'operation_id': 'auto-' + entry['book']['id'], 'automatic': True})
    assert result['status'] == 'review_required'
    server.deliver.assert_not_called()
    # The reader can explicitly send a reviewed copy afterward.
    assert app.send(entry, {'operation_id': 'manual-operation-001'})['status'] == 'queued'
    server.deliver.assert_called_once()


def test_unrequested_automatic_send_is_rejected(app):
    entry = imported(app)
    result = app.send(entry, {'operation_id': 'auto-' + entry['book']['id'], 'automatic': True})
    assert result['status'] == 'review_required'
    server.deliver.assert_not_called()


def test_deleted_book_cannot_start_delivery_after_export(app, monkeypatch):
    entry = imported(app)
    original = app.export
    def export(*args):
        result = original(*args)
        with app.lock:
            entry['deleted'] = True
            app.books.pop(entry['book']['id'])
        return result
    monkeypatch.setattr(app, 'export', export)
    result = app.send(entry, {'operation_id': 'test-operation-0001'})
    assert result['status'] == 'error' and 'closed' in result['message']
    server.deliver.assert_not_called()


def test_other_operation_cannot_overlap_an_active_send(app, monkeypatch):
    entry = imported(app)
    def deliver(*args):
        with pytest.raises(ValueError, match='already in progress'):
            app.send(entry, {'operation_id': 'test-operation-0002'})
        return {'status': 'queued'}
    monkeypatch.setattr(server, 'deliver', MagicMock(side_effect=deliver))
    assert app.send(entry, {'operation_id': 'test-operation-0001'})['status'] == 'queued'
    server.deliver.assert_called_once()


@pytest.mark.skipif(not shutil.which('node'), reason='Node is needed for frontend async regressions')
def test_frontend_abandonment_wrong_book_and_lost_reply_retries():
    # Execute the real function definitions with a small DOM and mocked I/O.
    # No browser, real fetch, mail, or user settings are accessed.
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {value:'',textContent:'',hidden:false,disabled:false,
    focus(){}, classList:{toggle(){},add(){},remove(){}},setAttribute(){},removeAttribute(){}});
  return elements.get(id);
}
const sandbox = {document:{getElementById:element},window:{scrollTo(){}},setTimeout,
  crypto:{getRandomValues:value=>require('node:crypto').webcrypto.getRandomValues(value)}, URL, URLSearchParams,
  fetch:()=>{throw new Error('Unexpected network call');}};
vm.createContext(sandbox);
vm.runInContext(source.slice(0,source.indexOf("$('settings-form').addEventListener"))+
  '\nglobalThis.api={state,sendKindle,pollJob,reset};',sandbox);
const {state,sendKindle,pollJob,reset} = sandbox.api;
const book = id => ({id,title:'Reading',blocks:[{id:'p',kind:'paragraph',text:'Readable words.'}]});
const response = value => ({json:async()=>value});
const deferred = () => {let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};};
function prepare(id) {state.book=book(id);state.sendOperation=null;state.sending=false;
  element('book-title').value='Reading';element('book-language').value='en';}
(async()=>{
  // A completed conversion arriving after a page reset cannot trigger send.
  const job=deferred();const calls=[];
  sandbox.request=async(url)=>{calls.push(url);return job.promise;};
  state.generation=1;let loaded=false;sandbox.loadBook=()=>{loaded=true;};
  const oldPoll=pollJob('old-job',1);state.generation=2;
  job.resolve(response({status:'complete',book_id:'old-book',auto_send_requested:true}));
  await oldPoll;assert.equal(loaded,false);assert.equal(calls.length,1);

  // Even an old server's auto-send flag cannot make an active Prepare send.
  state.generation=3;loaded=false;const reviewCalls=[];
  sandbox.request=async(url)=>{reviewCalls.push(url);return response(url.includes('/jobs/')?
    {status:'complete',book_id:'review-book',auto_send_requested:true}:book('review-book'));};
  await pollJob('review-job',3);assert.equal(loaded,true);
  assert.equal(reviewCalls.some(url=>url.endsWith('/send')),false);

  // Changing books during the settings request never sends the old payload
  // to the new book's URL (and never sends the abandoned old book either).
  prepare('first-book');const settings=deferred();
  sandbox.refreshSettings=()=>settings.promise;
  const sends=[];sandbox.request=async(url,options)=>{sends.push(url);return response({ok:true});};
  const pending=sendKindle({automatic:true});await reset();prepare('second-book');
  settings.resolve({configured:true,auto_send:true});await pending;
  assert.equal(sends.filter(url=>url.endsWith('/send')).length,0);

  // A lost HTTP reply retries the same operation; a successful deliberate
  // Send again receives a fresh ID instead of reusing that completed send.
  prepare('retry-book');sandbox.refreshSettings=async()=>({configured:true});
  const attempts=[];sandbox.request=async(url,options)=>{
    attempts.push({url,body:JSON.parse(options.body)});
    if(attempts.length===1)throw new Error('Lost reply');
    return response({ok:true,status:'queued',message:'Queued.'});
  };
  await sendKindle({automatic:true});await sendKindle();await sendKindle();
  assert.equal(attempts.length,3);
  assert.equal(attempts[0].url,'/api/books/retry-book/send');
  assert.equal(attempts[0].body.operation_id,attempts[1].body.operation_id);
  assert.equal(attempts[1].body.automatic,true);
  assert.notEqual(attempts[1].body.operation_id,attempts[2].body.operation_id);
  assert.match(attempts[2].body.operation_id,/^[a-f0-9]{32}$/);
  assert.equal(attempts[2].body.automatic,false);
  process.stdout.write('frontend async guards passed\n');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    path = Path(server.__file__).parent / 'static' / 'app.js'
    result = subprocess.run([shutil.which('node'), '-e', script, str(path)], text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'frontend async guards passed' in result.stdout
