/* Verify a complete, hash-checked app shell; repair missing files without mixing. */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const {webcrypto} = require('crypto');
const base = path.resolve(__dirname,'..');
const source = fs.readFileSync(path.join(base,'sw.js'),'utf8');

async function makeWorker() {
  const listeners = {};
  const stored = new Map();
  let activated = false;
  let offline = false;
  let tampered = false;
  let fetchCount = 0;
  const cache = {
    async put(k,v) {stored.set(k,Buffer.from(await v.arrayBuffer()));},
    async match(k) {return stored.has(k)?new Response(stored.get(k),{status:200}):undefined;}
  };
  const sandbox = {
    self: {location:{origin:'https://seth.example'},
      addEventListener(name,callback) {listeners[name]=callback;},
      skipWaiting() {activated = true;},clients:{claim:async()=>{}}},
    caches: {open:async()=>cache,keys:async()=>[]},
    crypto:webcrypto,fetch:async function(url) {
      fetchCount++;
      if (offline) throw new Error('offline');
      const file = url === '/' ? 'index.html' : url.slice(1);
      let bytes=fs.readFileSync(path.join(base,file));
      if (tampered && url === '/app.js') bytes=Buffer.from('unexpected content');
      return new Response(bytes,{status:200});
    },
    Response,Promise,URL,Uint8Array,Array,Error
  };
  vm.runInNewContext(source,sandbox,{filename:'sw.js'});
  async function install(){let installed;listeners.install({waitUntil(p){installed=p;}});await installed;}
  async function get(url){
    let handled;
    listeners.fetch({request:{url:'https://seth.example'+url,method:'GET'},respondWith(p){handled=p;}});
    return handled?await handled:null;
  }
  return {install,get,stored,cache,setOffline:v=>{offline=v;},setTampered:v=>{tampered=v;},count:()=>fetchCount,activated:()=>activated};
}

async function test(){
  let w=await makeWorker();
  await w.install();
  if (!w.activated() || w.stored.size!==8) throw Error('verified shell not activated');
  const initial=w.count();
  if ((await w.get('/app.js')).status!==200 || w.count()!==initial) throw Error('cache hit caused network traffic');
  if (await w.get('/api/phone')) throw Error('private API intercepted by service worker');
  w.stored.delete('/app.js');
  const repaired=await w.get('/app.js');
  if (repaired.status!==200 || !w.stored.has('/app.js')) throw Error('missing cache entry not repaired');
  if (!(await repaired.text()).includes('const APP_VERSION')) throw Error('wrong repaired asset');
  w.stored.delete('/app.js');w.setTampered(true);
  const rejected=await w.get('/app.js');
  if (rejected.status!==503 || w.stored.has('/app.js')) throw Error('corrupt app shell was served');
  w.setTampered(false);w.setOffline(true);
  if ((await w.get('/app.js')).status!==503) throw Error('missing offline shell was silently served');
  w=await makeWorker();w.setTampered(true);
  let failed=false;
  try{await w.install();}catch(e){failed=String(e).includes('Inconsistent');}
  if (!failed || w.activated() || w.stored.size) throw Error('tampered shell installed');
  console.log('Service-worker checks: verified, cached, repaired, corrupt rejected, offline rejected, APIs ignored.');
}
test().catch(e=>{console.error(e);process.exitCode=1;});
