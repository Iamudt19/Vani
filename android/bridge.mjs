import http from 'node:http';
import https from 'node:https';
import fs from 'node:fs';
import {randomInt} from 'node:crypto';
import {execFileSync} from 'node:child_process';
import {networkInterfaces} from 'node:os';
process.chdir('.runtime/webphone');
const ips = Object.values(networkInterfaces()).flat().filter(i=>i.family==='IPv4' && /^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/.test(i.address)).map(i=>i.address);
const ip=process.argv[2] || ips.find(x=>x===fs.readFileSync('address.txt','utf8').trim()) || ips[0];
if(!ips.includes(ip)) throw Error('Connect the Mac to private Wi-Fi first.');
process.umask(0o077);
const ssl=(...args)=>execFileSync('/usr/bin/openssl',args,{stdio:'ignore'});
fs.writeFileSync('android.cnf','subjectAltName=IP:'+ip+',IP:127.0.0.1\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n');
ssl('req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=Vani Android','-keyout','android.key','-out','android.csr');
ssl('x509','-req','-in','android.csr','-CA','vani-local-ca.crt','-CAkey','ca.key','-set_serial',String(Date.now()),'-days','90','-sha256','-extfile','android.cnf','-out','android.crt');
if(!fs.existsSync('android.pin')) fs.writeFileSync('android.pin',String(randomInt(10000000,100000000)));
const pin=fs.readFileSync('android.pin','utf8').trim();
let panel='',updated=0;
function json(res,status,obj){
 res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});
 res.end(JSON.stringify(obj));
}
http.createServer(async(req,res)=>{
 const origin=req.headers.origin;
 if(req.headers.host!=='127.0.0.1:8776'||!/^http:\/\/(localhost|127\.0\.0\.1):(8770|8771|5173)$/.test(origin)||req.url!=='/panel')return res.writeHead(403).end();
 res.setHeader('Access-Control-Allow-Origin',origin);
 res.setHeader('Access-Control-Allow-Headers','Content-Type');
 if(req.method==='OPTIONS')return res.writeHead(204).end();
 if(req.method!=='POST'||req.headers['content-type']!=='application/json')return res.writeHead(400).end();
 try{
  let body='';req.setEncoding('utf8');
  for await(const part of req){body+=part;if(body.length>64000)throw Error();}
  const value=JSON.parse(body).panel;
  if(typeof value!=='string')throw Error();
  panel=value;updated=Date.now();res.writeHead(204).end();
 }catch{res.writeHead(400).end();}
}).listen(8776,'127.0.0.1');
let failures=0;
setInterval(()=>failures=0,30000);
https.createServer({key:fs.readFileSync('android.key'),cert:fs.readFileSync('android.crt')},(req,res)=>{
 if(failures>=15)return json(res,429,{error:'Wait 30 seconds before pairing again.'});
 if(req.headers['x-vani-pin']!==pin){failures++;return json(res,403,{error:'Check the Mac pairing code.'});}
 if(req.url==='/panel')return json(res,200,{panel:Date.now()-updated<12000?panel:null});
 if(req.method!=='POST'||!/^\/api\/(start|text|audio|state|end)$/.test(req.url)||!(Number(req.headers['content-length'])<=240000))return res.writeHead(400).end();
 const headers={};
 for(const k of ['content-length','content-type','x-vani-call','x-vani-utterance'])if(req.headers[k])headers[k]=req.headers[k];
 const upstream=http.request({host:'127.0.0.1',port:8772,method:'POST',path:req.url,headers},r=>{res.writeHead(r.statusCode,{'Content-Type':'application/json'});r.pipe(res)});
 upstream.on('error',()=>{if(!res.headersSent)json(res,503,{error:'Start Vani Phone on the Mac.'});else res.destroy()});
 req.pipe(upstream);
}).listen(8775,ip,()=>console.log('Vani Android • Mac IP:',ip,' • Pairing code:',pin,'\nKeep this window open. Press Control-C to stop.'));
