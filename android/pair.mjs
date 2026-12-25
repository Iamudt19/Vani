import {createRequire} from 'node:module';
import {randomBytes} from 'node:crypto';
import {dirname,resolve} from 'node:path';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
const require=createRequire(import.meta.url);
const QR=require(resolve(dirname(process.execPath),'../lib/node_modules/npm/node_modules/qrcode-terminal/vendor/QRCode'));
const dir=resolve(import.meta.dirname,'../.runtime/webphone');
const read=name=>fs.readFileSync(resolve(dir,'android.'+name));
const ip=read('cnf').toString().match(/IP:([\d.]+)/)[1];
let ticket='',until=0;
const style='<meta name="viewport" content="width=device-width,initial-scale=1"><style>body{font:18px system-ui;color:#172332;background:#eff4fa;text-align:center;padding:6vh 12px}svg{width:min(84vw,410px);border-radius:24px}a{background:#165bc3;color:white;padding:16px 26px;border-radius:40px;text-decoration:none;display:inline-block}</style>';
function html(res,body){
 res.writeHead(200,{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY'});
 res.end('<!doctype html><title>Vani • Pair phone</title>'+style+body);
}
http.createServer((req,res)=>{
 if(req.headers.host!=='127.0.0.1:8779'||req.url!=='/'||req.headers['sec-fetch-site']==='cross-site')return res.writeHead(403).end();
 if(Date.now()>=until){
   ticket=randomBytes(24).toString('hex');until=Date.now()+120000;
 }
 const qr=new QR(-1,0);qr.addData('http://'+ip+':8777/pair#'+ticket);qr.make();
 const n=qr.getModuleCount();let path='';
 for(let y=0;y<n;y++)for(let x=0;x<n;x++)if(qr.isDark(y,x))path+='M'+(x+4)+' '+(y+4)+'h1v1h-1z';
 html(res,'<h1>Pair Vani Call</h1><p>Install the updated APK, then scan with your Android camera on the same Wi-Fi.</p><svg viewBox="0 0 '+(n+8)+' '+(n+8)+'" shape-rendering="crispEdges"><rect width="100%" height="100%" fill="white"/><path d="'+path+'"/></svg><p>Tap Open Vani Call if prompted. Keep this code private.</p><p id="timer"></p><script>const expiry='+until+';setInterval(()=>{let s=Math.ceil((expiry-Date.now())/1000);if(s<=0)location.reload();else document.getElementById("timer").textContent="New code in "+s+" seconds"},500)</script>');
}).listen(8779,'127.0.0.1',()=>console.log('Scan the QR on this Mac: http://127.0.0.1:8779/'));
http.createServer((req,res)=>{
 if(req.url!=='/pair')return res.writeHead(404).end();
 html(res,`<h1>Connect to Vani</h1><p>Open the installed app to finish pairing.</p><a id="open">Open Vani Call</a><script>
 const t=location.hash.slice(1);history.replaceState(null,'','/pair');
 const button=document.getElementById('open');
 if(/^[0-9a-f]{48}$/.test(t)){
 const target='pair/${ip}/'+t;
 button.href='intent://'+target+'#Intent;scheme=vanicall;package=in.careplus.vani;end';
 location.href='vanicall://'+target;
 }else button.textContent='Scan a fresh QR on your Mac';
 </script>`);
}).listen(8777,ip);
https.createServer({key:read('key'),cert:read('crt')},(req,res)=>{
 res.setHeader('Cache-Control','no-store');
 if(req.method!=='POST'||req.url!=='/pair'||Date.now()>=until||!ticket||req.headers['x-vani-pin']!==ticket)return res.writeHead(403).end('{}');
 until=0;ticket='';
 res.end(JSON.stringify({pin:read('pin').toString().trim()}));
}).listen(8778,ip);
