package in.careplus.vani;

import android.app.Activity;
import android.content.pm.PackageManager;
import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.media.*;
import android.os.*;
import android.view.*;
import android.widget.*;
import android.util.Base64;
import org.json.*;
import java.io.*;
import java.net.*;
import java.util.concurrent.*;

public class Main extends Activity {
    final Handler ui=new Handler(Looper.getMainLooper());
    final ExecutorService jobs=Executors.newFixedThreadPool(4);
    final int ink=0xff19202b,grey=0xff505e72,blue=0xffd4e5ff,base=0xfff9f9ff;
    LinearLayout screen;
    android.app.AlertDialog inbox;
    TextView status,panel,phase,number,timer,reply;
    String ip="",pin="",token="",digits="100",answer="",history="";
    int generation,segment,pairId;
    boolean visible,busy,polling,live,muted,speaker,pad,connected;
    volatile int capture;
    long started;
    volatile boolean extendedPause;
    int pauseMs;
    String latencyReport="";
    MediaPlayer player;
    AudioManager audio;
    byte[] last;
    int dp(int n){return Math.round(n*getResources().getDisplayMetrics().density);}
    LinearLayout box(LinearLayout parent,boolean horizontal,int height,float weight){
        LinearLayout v=new LinearLayout(this);v.setOrientation(horizontal?0:1);v.setGravity(Gravity.CENTER);
        parent.addView(v,new LinearLayout.LayoutParams(-1,height,weight));return v;
    }
    TextView text(LinearLayout parent,String title,int size,int color,int w,int height,float weight){
        TextView v=new TextView(this);v.setText(title);v.setTextSize(size);v.setTextColor(color);
        v.setGravity(Gravity.CENTER);v.setIncludeFontPadding(false);
        parent.addView(v,new LinearLayout.LayoutParams(w,height,weight));return v;
    }
    TextView label(LinearLayout parent,String title,int size,int color,int height){
        return text(parent,title,size,color,-1,dp(height),0);
    }
    void pill(View v,int color,Runnable click){
        GradientDrawable bg=new GradientDrawable();bg.setColor(color);bg.setCornerRadius(dp(70));
        v.setBackground(new android.graphics.drawable.RippleDrawable(android.content.res.ColorStateList.valueOf(0x29003771),bg,null));
        v.setOnClickListener(x->{x.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);click.run();});
    }
    void icon(LinearLayout parent,String name,int width,int height,int bg,String glyph,Runnable click){
        View v=new View(this){
            protected void onDraw(Canvas c){
                super.onDraw(c);c.translate(getWidth()/2f,getHeight()/2f);c.scale(dp(28)/24f,dp(28)/24f);c.translate(-12,-12);
                Paint p=new Paint(3);p.setColor(glyph.startsWith("phone")?Color.WHITE:ink);
                p.setStrokeWidth(2);p.setStrokeCap(Paint.Cap.ROUND);
                if(glyph.startsWith("phone")){
                    if(glyph.endsWith("end"))c.rotate(135,12,12);
                    Path s=new Path();s.moveTo(4,3);s.lineTo(8,3);s.lineTo(9,8);s.lineTo(6.8f,10.3f);
                    s.quadTo(9,15,13.7f,17.2f);s.lineTo(16,15);s.lineTo(21,16);s.lineTo(21,20);
                    s.quadTo(21,22,18,21);s.quadTo(5,18,3,6);s.quadTo(2,3,4,3);c.drawPath(s,p);
                }else if(glyph.equals("pad")){
                    for(int i=0;i<10;i++)c.drawCircle(i==9?12:6+i%3*6,4+i/3*5.4f,1.65f,p);
                }else if(glyph.equals("mic")){
                    c.drawRoundRect(9,2,15,14,3,3,p);p.setStyle(Paint.Style.STROKE);
                    c.drawArc(5,4,19,18,0,180,false,p);c.drawLine(12,18,12,22,p);
                    if(muted)c.drawLine(2,2,22,22,p);
                }else if(glyph.equals("sound")){
                    Path a=new Path();a.moveTo(2,9);a.lineTo(6,9);a.lineTo(11,4);a.lineTo(11,20);a.lineTo(6,15);a.lineTo(2,15);c.drawPath(a,p);
                    p.setStyle(Paint.Style.STROKE);c.drawArc(6,6,17,18,-45,90,false,p);c.drawArc(1,2,21,22,-48,96,false,p);
                }else{
                    p.setStyle(Paint.Style.STROKE);Path a=new Path();a.moveTo(2,12);a.lineTo(8,5);a.lineTo(22,5);a.lineTo(22,19);a.lineTo(8,19);a.close();c.drawPath(a,p);
                    c.drawLine(12,9,18,15,p);c.drawLine(12,15,18,9,p);
                }
            }};
        v.setContentDescription(name);pill(v,bg,click);parent.addView(v,new LinearLayout.LayoutParams(dp(width),dp(height)));
        if(glyph.equals("delete"))v.setOnLongClickListener(x->{digits="";number.setText("");return true;});
    }
    public void onCreate(Bundle b){
        super.onCreate(b);audio=(AudioManager)getSystemService(AUDIO_SERVICE);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        getWindow().getDecorView().setSystemUiVisibility(0x2010);
        getWindow().setStatusBarColor(base);getWindow().setNavigationBarColor(base);
        screen=new LinearLayout(this);screen.setOrientation(1);screen.setGravity(Gravity.CENTER);
        screen.setOnApplyWindowInsetsListener((v,i)->{v.setPadding(dp(14),i.getSystemWindowInsetTop()+dp(6),dp(14),i.getSystemWindowInsetBottom()+dp(8));return i;});
        setContentView(screen);panel=new TextView(this);panel.setText("Waiting for sync…");
        ip=getPreferences(0).getString("ip","");pin=getPreferences(0).getString("pin","");
        history=getPreferences(0).getString("history","");
        home();pair(getIntent());
    }
    void home(){
        screen.removeAllViews();screen.setBackgroundColor(base);
        LinearLayout top=box(screen,true,dp(46),0);
        TextView title=text(top,"Phone",25,ink,0,-1,1);title.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);title.setPadding(dp(12),0,0,0);
        status=text(top,connected?"Connected":"Scan QR",14,grey,dp(126),dp(40),0);
        pill(status,blue,this::help);
        box(screen,false,0,.35f);
        label(screen,digits.equals("100")?"Vani  •  CarePlus":"",16,grey,32);
        keypad();
        LinearLayout foot=box(screen,true,dp(76),0);
        icon(foot,"Call",dpWidth(),60,0xff087b42,"phone",this::dial);
        LinearLayout nav=box(screen,true,dp(48),0);
        nav(nav,"Recents",()->sheet("Recents",history.isEmpty()?"No calls yet":history));
        nav(nav,"Keypad",()->{digits="100";number.setText(digits);});
        nav(nav,"Inbox",this::showInbox);
    }
    int dpWidth(){return Math.min(150,getResources().getConfiguration().screenWidthDp/3);}
    void nav(LinearLayout row,String name,Runnable cb){
        TextView v=text(row,name,15,ink,0,dp(42),1);pill(v,name.equals("Keypad")?blue:0,cb);
    }
    void keypad(){
        LinearLayout line=box(screen,true,dp(live?48:72),0);
        text(line,"",1,ink,dp(52),-1,0);
        number=text(line,digits,live?26:36,ink,0,-1,1);number.setSingleLine();number.setEllipsize(android.text.TextUtils.TruncateAt.START);
        icon(line,"Delete",52,44,0,"delete",()->{if(!digits.isEmpty())digits=digits.substring(0,digits.length()-1);number.setText(digits);});
        String[] letters={"","ABC","DEF","GHI","JKL","MNO","PQRS","TUV","WXYZ","","+",""};
        for(int i=0;i<4;i++){
            LinearLayout row=box(screen,true,0,1);
            for(int j=0;j<3;j++){
                int ix=i*3+j;String d="123456789*0#".substring(ix,ix+1);
                LinearLayout key=new LinearLayout(this);key.setGravity(Gravity.CENTER);key.setOrientation(1);
                LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(0,-1,1);int m=dp(4);lp.setMargins(m,m,m,m);row.addView(key,lp);
                TextView digit=label(key,d,live?24:30,ink,live?29:35);
                if(!letters[ix].isEmpty()){TextView l=label(key,letters[ix],11,grey,15);l.setLetterSpacing(.15f);}
                key.setContentDescription(d+" "+letters[ix]);pill(key,live?0xfff7faff:0xffe9eef6,()->{
                    if(live&&d.equals("#")){submit(digits);return;}
                    if(live&&d.equals("*"))digits="";
                    else if(digits.length()<24)digits+=d;
                    number.setText(digits);
                });
            }
        }
    }
    void showInbox(){inbox=new android.app.AlertDialog.Builder(this).setTitle("Caller Phone").setMessage(panel.getText()).setPositiveButton("Close",null).show();}
    void sheet(String title,String message){
        new android.app.AlertDialog.Builder(this).setTitle(title).setMessage(message).setPositiveButton("Close",null).show();
    }
    void dial(){
        if(!connected){help();return;}
        if(digits.isEmpty()){digits="100";number.setText(digits);return;}
        if(!digits.equals("100")){sheet("Number unavailable","Only 100 connects to Vani over Wi-Fi.");return;}
        if(checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)!=0){requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO},1);return;}
        begin();
    }
    void help(){
        if(!connected){scan();return;}
        new android.app.AlertDialog.Builder(this).setTitle("Connected to "+ip).setPositiveButton("Scan QR",(d,i)->scan()).setNegativeButton("Close",null).show();
    }
    void scan(){
        if(checkSelfPermission(android.Manifest.permission.CAMERA)!=0){requestPermissions(new String[]{android.Manifest.permission.CAMERA},2);return;}
        startActivityForResult(new android.content.Intent(this,Scanner.class),7);
    }
    protected void onActivityResult(int request,int result,android.content.Intent data){
        super.onActivityResult(request,result,data);
        if(request==7&&result==RESULT_OK&&data!=null)pair(data);
    }
    public void onRequestPermissionsResult(int r,String[] p,int[] g){if(r==2){if(g.length>0&&g[0]==0)scan();else sheet("Camera access needed","Allow Camera in Settings → Apps → Vani Call → Permissions, then tap Scan QR.");return;}if(r==1&&!live&&visible&&connected)begin();}
    void begin(){
        live=true;digits="";started=0;muted=false;speaker=false;answer="";pad=false;busy=true;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        audio.setMode(AudioManager.MODE_IN_COMMUNICATION);route();setVolumeControlStream(AudioManager.STREAM_VOICE_CALL);
        inCall();turn("start","{\"number\":\"100\"}".getBytes());
    }
    void route(){
        if(Build.VERSION.SDK_INT>=31){
            int type=speaker?AudioDeviceInfo.TYPE_BUILTIN_SPEAKER:AudioDeviceInfo.TYPE_BUILTIN_EARPIECE;
            for(AudioDeviceInfo d:audio.getAvailableCommunicationDevices())if(d.getType()==type){audio.setCommunicationDevice(d);return;}
        }
        audio.setSpeakerphoneOn(speaker);
    }
    void action(LinearLayout row,String name,String glyph,boolean active,Runnable cb){
        LinearLayout group=new LinearLayout(this);group.setGravity(Gravity.CENTER);group.setOrientation(1);
        row.addView(group,new LinearLayout.LayoutParams(0,-1,1));
        icon(group,name,72,58,active?0xffa4c8ff:0xfffafbff,glyph,cb);label(group,name,14,ink,30);
    }
    void inCall(){
        screen.removeAllViews();screen.setBackground(new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,new int[]{0xffeaf2ff,0xffd9e4f5}));
        timer=label(screen,"Calling…",16,grey,36);
        if(!pad){
            box(screen,false,0,1);
            TextView avatar=text(screen,"V",48,0xff154578,dp(104),dp(104),0);pill(avatar,0xffbcd9ff,()->sheet("Vani","CarePlus • 100"));
        }
        label(screen,"Vani",pad?26:38,ink,pad?40:62);
        phase=label(screen,"",15,grey,30);
        if(pad){keypad();TextView done=label(screen,"Hide keypad   •   # sends digits",15,ink,42);pill(done,0,()->{pad=false;inCall();listen();});}
        else{
            reply=label(screen,answer,16,ink,72);reply.setMaxLines(3);reply.setEllipsize(android.text.TextUtils.TruncateAt.END);
            reply.setOnClickListener(v->sheet("Vani",answer+latencyReport));box(screen,false,0,1);
            LinearLayout row=box(screen,true,dp(98),0);
            action(row,"Mute","mic",muted,()->{muted=!muted;capture++;inCall();listen();});
            action(row,"Keypad","pad",false,()->{capture++;pad=true;digits="";inCall();});
            action(row,"Speaker","sound",speaker,()->{speaker=!speaker;route();inCall();});
            LinearLayout options=box(screen,true,dp(52),0);
            nav(options,"Message",this::message);nav(options,"Replay",()->{if(!busy&&last!=null)play();});nav(options,"Inbox",this::showInbox);
        }
        LinearLayout bottom=box(screen,true,dp(90),0);
        icon(bottom,"End call",82,64,0xffc92331,"phone-end",this::hangup);update();
    }
    void message(){
        EditText e=new EditText(this);e.setHint("Type a message");
        new android.app.AlertDialog.Builder(this).setView(e).setPositiveButton("Send",(d,i)->submit(e.getText().toString())).setNegativeButton("Cancel",null).show();
    }
    void submit(String s){
        if(!live||busy||token.isEmpty()||s.trim().isEmpty())return;
        digits="";pad=false;inCall();turn("text",("{\"text\":"+JSONObject.quote(s.trim())+"}").getBytes());
    }
    void update(){
        if(!live)return;
        long t=(SystemClock.elapsedRealtime()-started)/1000;
        timer.setText(started==0?"Calling…":String.format(java.util.Locale.US,"%02d:%02d",t/60,t%60));
        phase.setText("100   ·   "+(busy?(started==0?"Connecting…":"Thinking…"):player!=null?"Vani speaking":muted?"Muted":pad?"Keypad":checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)!=0?"Text only":"Listening"));
    }
    protected void onNewIntent(android.content.Intent i){super.onNewIntent(i);pair(i);}
    void pair(android.content.Intent i){
        android.net.Uri u=i.getData();if(live||u==null||!"vanicall".equals(u.getScheme())||!"pair".equals(u.getHost())||u.getPathSegments().size()!=2)return;
        String h=u.getPathSegments().get(0),t=u.getPathSegments().get(1);
        if(!h.matches("(10[.]\\d{1,3}|192[.]168|172[.](1[6-9]|2[0-9]|3[01]))[.]\\d{1,3}[.]\\d{1,3}")||!t.matches("[a-f0-9]{48}"))return;
        int id=++pairId;status.setText("Pairing…");connected=false;
        jobs.execute(()->{
            try{
                String p=request(h,t,"pair","",new byte[0],0).getString("pin");
                request(h,p,"panel","",null,0);
                ui.post(()->{if(id!=pairId)return;ip=h;pin=p;connected=true;status.setText("Connected");
                    getPreferences(0).edit().putString("ip",ip).putString("pin",pin).apply();poll();});
            }catch(Exception ex){ui.post(()->{if(id==pairId){status.setText("Scan QR");sheet("Could not pair","Check Wi-Fi and scan the latest QR on the Mac.");}});}
        });
    }
    JSONObject request(String h,String p,String path,String t,byte[] data,int seq)throws Exception{
        HttpURLConnection c=(HttpURLConnection)new URL("https://"+h+(path.equals("pair")?":8778/":":8775/")+path).openConnection();
        c.setConnectTimeout(3500);c.setReadTimeout(data==null?5000:90000);c.setInstanceFollowRedirects(false);
        c.setRequestProperty("X-Vani-Pin",p);
        try{
            if(data!=null){
                c.setDoOutput(true);c.setFixedLengthStreamingMode(data.length);
                c.setRequestProperty("Content-Type",path.endsWith("audio")?"audio/pcm":"application/json");
                c.setRequestProperty("X-Vani-Call",t);c.setRequestProperty("X-Vani-Utterance",""+seq);
                try(OutputStream out=c.getOutputStream()){out.write(data);}
            }
            int rc=c.getResponseCode();
            try(InputStream in=rc==200?c.getInputStream():c.getErrorStream()){
                ByteArrayOutputStream buf=new ByteArrayOutputStream();byte[] block=new byte[8192];int n;
                while((n=in.read(block))!=-1){buf.write(block,0,n);if(buf.size()>9000000)throw new IOException();}
                JSONObject obj=new JSONObject(buf.toString("UTF-8"));
                if(rc!=200)throw new IOException(obj.optString("error","Connection failed"));
                return obj;
            }
        }finally{c.disconnect();}
    }
    final Runnable refresh=new Runnable(){int tick;public void run(){update();if(tick++%2==0)poll();ui.postDelayed(this,1000);}};
    void poll(){
        if(ip.isEmpty()||polling||!visible)return;
        polling=true;String h=ip,p=pin;int id=pairId;
        jobs.execute(()->{
            try{
                JSONObject obj=request(h,p,"panel","",null,0);
                ui.post(()->{if(id==pairId&&h.equals(ip)){
                    connected=true;status.setText("Connected");
                    panel.setText(obj.isNull("panel")?"Open Voice Call on the Mac to sync.":obj.optString("panel"));
                    if(inbox!=null&&inbox.isShowing())inbox.setMessage(panel.getText());
                }});
            }catch(Exception ex){ui.post(()->{if(id==pairId){connected=false;status.setText("Scan QR");panel.setText("Sync paused");}});}
            finally{ui.post(()->polling=false);}
        });
    }
    void turn(String path,byte[] data){
        capture++;stopAudio();busy=true;update();
        final long submitted=SystemClock.elapsedRealtime();
        final int endpoint=path.equals("audio")?pauseMs:0;
        int id=generation,seq=++segment;String h=ip,p=pin,t=token;
        jobs.execute(()->{
            try{
                JSONObject obj=request(h,p,"api/"+path,t,data,seq);
                byte[] bytes=Base64.decode(obj.getString("audio"),0);
                ui.post(()->{
                    if(id!=generation){if(obj.has("call")&&!jobs.isShutdown())end(h,p,obj.optString("call"));return;}
                    busy=false;token=obj.optString("call",t);
                    if(started==0)started=SystemClock.elapsedRealtime();
                    answer=obj.optString("reply");last=bytes;
                    if(obj.optBoolean("ended"))token="";
                    extendedPause=obj.optBoolean("extendedPause");
                    if(!pad)reply.setText(answer);play();
                    JSONObject timing=obj.optJSONObject("timingMs");
                    latencyReport="";
                    if(timing!=null&&timing.has("voice")&&player!=null){
                        int elapsed=(int)(SystemClock.elapsedRealtime()-submitted);
                        int queue=timing.optInt("queue"),recognition=timing.optInt("recognition"),route=timing.optInt("answer"),voice=timing.optInt("voice");
                        int[] times={endpoint,queue,recognition,route,voice,Math.max(0,elapsed-queue-recognition-route-voice)};
                        String[] names={"Pause","Queue","Recognition","Answer","Voice","Transfer and playback"};
                        int longest=0;
                        StringBuilder details=new StringBuilder();
                        for(int i=0;i<times.length;i++){
                            if(times[i]>times[longest])longest=i;
                            details.append("\n").append(names[i]).append(" ").append(times[i]).append(" ms");
                        }
                        latencyReport="\n\nEstimated "+(elapsed+endpoint)+" ms · Longest stage: "+names[longest]+details;
                    }
                });
            }catch(Exception e){ui.post(()->{if(id==generation){
                hangup();if(visible)sheet("Call interrupted",e.getMessage()==null?"Check your Wi-Fi.":e.getMessage());
            }});}
        });
    }
    void stopAudio(){if(player!=null){player.release();player=null;}}
    void playbackDone(){
        stopAudio();if(token.isEmpty()){hangup();return;}update();listen();
    }
    void play(){
        capture++;stopAudio();if(last==null)return;
        File f=new File(getCacheDir(),"reply.wav");
        try(FileOutputStream out=new FileOutputStream(f)){
            out.write(last);player=new MediaPlayer();
            player.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build());
            player.setDataSource(f.getPath());player.setOnCompletionListener(m->{if(player==m)playbackDone();});
            player.setOnErrorListener((m,w,e)->{if(player==m)playbackDone();return true;});
            player.prepare();player.start();update();
        }catch(Exception e){playbackDone();}
        finally{f.delete();}
    }
    void listen(){
        if(!live||busy||player!=null||muted||pad||token.isEmpty()||checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)!=0)return;
        int id=++capture;
        ui.postDelayed(()->{if(id==capture)jobs.execute(()->record(id));},260);
    }
    void record(int id){
        AudioRecord r=null;short[] frame=new short[320];byte[] pcm=new byte[240000];
        int size=0,quiet=0,voice=0;
        try{
            r=new AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION,8000,16,2,Math.max(8192,AudioRecord.getMinBufferSize(8000,16,2)));
            r.startRecording();
            while(id==capture&&size+640<=pcm.length){
                int n=r.read(frame,0,frame.length);if(n<=0)throw new IOException();
                double power=0;
                for(int j=0;j<n;j++){short x=frame[j];power+=(double)x*x;pcm[size++]=(byte)x;pcm[size++]=(byte)(x>>8);}
                if(power/n>320*320){voice++;quiet=0;}else quiet++;
                if(voice<3&&quiet>=5)voice=0;
                if(voice==0&&size>4800){System.arraycopy(pcm,size-4800,pcm,0,4800);size=4800;}
                if(voice>=3&&quiet>=(extendedPause||voice<6?23:10))break;
            }
            byte[] data=java.util.Arrays.copyOf(pcm,size);
            int pause=quiet*40;
            ui.post(()->{if(id==capture){pauseMs=pause;turn("audio",data);}});
        }catch(Exception e){ui.post(()->{if(id==capture){muted=true;inCall();sheet("Microphone unavailable","Use Message or unmute to try again.");}});}
        finally{if(r!=null)r.release();}
    }
    void end(String h,String p,String t){
        jobs.execute(()->{try{request(h,p,"api/end",t,"{}".getBytes(),0);}catch(Exception ignored){}});
    }
    void hangup(){
        if(!live)return;
        generation++;capture++;busy=false;stopAudio();last=null;
        if(!token.isEmpty())end(ip,pin,token);token="";live=false;
        if(started!=0){
            history="Vani   ·   100     "+android.text.format.DateFormat.format("MMM d, h:mm a",System.currentTimeMillis())+"\n\n"+history;
            history=history.substring(0,Math.min(800,history.length()));getPreferences(0).edit().putString("history",history).apply();
        }
        if(Build.VERSION.SDK_INT>=31)audio.clearCommunicationDevice();else audio.setSpeakerphoneOn(false);
        audio.setMode(AudioManager.MODE_NORMAL);setVolumeControlStream(AudioManager.USE_DEFAULT_STREAM_TYPE);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);digits="100";home();
    }
    public void onBackPressed(){if(live&&pad){pad=false;inCall();listen();}else if(live)hangup();else super.onBackPressed();}
    protected void onStart(){super.onStart();visible=true;refresh.run();}
    protected void onStop(){visible=false;ui.removeCallbacks(refresh);hangup();super.onStop();}
    protected void onDestroy(){ui.postDelayed(jobs::shutdown,100000);super.onDestroy();}
}
