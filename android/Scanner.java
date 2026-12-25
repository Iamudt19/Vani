package in.careplus.vani;

import android.app.Activity;
import android.content.Intent;
import android.graphics.*;
import android.hardware.Camera;
import android.net.Uri;
import android.os.Bundle;
import android.view.*;
import android.widget.*;
import com.google.zxing.*;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.util.concurrent.*;

@SuppressWarnings("deprecation")
public final class Scanner extends Activity implements SurfaceHolder.Callback {
    final ExecutorService decoder=Executors.newSingleThreadExecutor();
    final QRCodeReader reader=new QRCodeReader();
    SurfaceView preview;
    TextView hint;
    Camera camera;
    boolean resumed,ready;
    int width,height;
    int dp(int n){return Math.round(getResources().getDisplayMetrics().density*n);}
    public void onCreate(Bundle state){
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON|WindowManager.LayoutParams.FLAG_SECURE);
        LinearLayout layout=new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);layout.setGravity(Gravity.CENTER);
        layout.setBackgroundColor(0xff10151d);layout.setPadding(dp(16),dp(36),dp(16),dp(36));
        TextView title=new TextView(this);title.setText("Scan Vani QR");title.setTextSize(26);title.setTextColor(Color.WHITE);
        layout.addView(title);
        hint=new TextView(this);hint.setText("Point your camera at the QR on your Mac.\nUse the same Wi-Fi on both devices.");
        hint.setTextColor(0xffd2e3ff);hint.setTextSize(16);hint.setGravity(Gravity.CENTER);hint.setPadding(0,dp(16),0,dp(24));layout.addView(hint);
        FrameLayout frame=new FrameLayout(this);
        int side=Math.min(getResources().getDisplayMetrics().widthPixels-dp(40),getResources().getDisplayMetrics().heightPixels/2);
        layout.addView(frame,new LinearLayout.LayoutParams(side,side));
        preview=new SurfaceView(this);frame.addView(preview,new FrameLayout.LayoutParams(-1,-1,Gravity.CENTER));
        preview.getHolder().addCallback(this);
        Button close=new Button(this);close.setText("Cancel");close.setAllCaps(false);close.setOnClickListener(v->finish());
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(dp(144),dp(56));lp.topMargin=dp(26);layout.addView(close,lp);
        setContentView(layout);
    }
    public void surfaceCreated(SurfaceHolder holder){ready=true;open();}
    public void surfaceDestroyed(SurfaceHolder holder){ready=false;release();}
    public void surfaceChanged(SurfaceHolder h,int format,int w,int height){}
    protected void onResume(){super.onResume();resumed=true;open();}
    protected void onPause(){resumed=false;release();super.onPause();}
    protected void onDestroy(){decoder.shutdownNow();super.onDestroy();}
    void release(){
        Camera old=camera;camera=null;
        if(old!=null){try{old.setOneShotPreviewCallback(null);old.stopPreview();}catch(RuntimeException ignored){}finally{old.release();}}
    }
    void open(){
        if(!ready||!resumed||camera!=null)return;
        try{
            Camera.CameraInfo info=new Camera.CameraInfo();int id=0;
            for(;id<Camera.getNumberOfCameras();id++){Camera.getCameraInfo(id,info);if(info.facing==Camera.CameraInfo.CAMERA_FACING_BACK)break;}
            camera=Camera.open(id);
            Camera.Parameters p=camera.getParameters();
            Camera.Size best=null;long score=Long.MAX_VALUE;
            for(Camera.Size s:p.getSupportedPreviewSizes()){
                long distance=Math.abs((long)s.width*s.height-1280*720);
                if(distance<score){best=s;score=distance;}
            }
            width=best.width;height=best.height;p.setPreviewSize(width,height);p.setPreviewFormat(ImageFormat.NV21);
            if(p.getSupportedFocusModes().contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE))
                p.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
            camera.setParameters(p);
            int angle=(info.orientation-getWindowManager().getDefaultDisplay().getRotation()*90+360)%360;
            camera.setDisplayOrientation(angle);
            int side=((View)preview.getParent()).getLayoutParams().width;
            int w=angle%180==0?width:height,h=angle%180==0?height:width;
            preview.setLayoutParams(new FrameLayout.LayoutParams(side*w/Math.min(w,h),side*h/Math.min(w,h),Gravity.CENTER));
            camera.setPreviewDisplay(preview.getHolder());camera.startPreview();next(camera);
        }catch(Exception e){release();hint.setText("Camera unavailable. Close other camera apps and try again.");}
    }
    void next(Camera source){
        if(source!=camera||!resumed)return;
        source.setOneShotPreviewCallback((bytes,cam)->{
            if(cam!=camera||!resumed)return;
            int w=width,h=height;
            decoder.execute(()->{
                String value=null;
                try{
                    int side=Math.min(w,h);
                    PlanarYUVLuminanceSource y=new PlanarYUVLuminanceSource(bytes,w,h,(w-side)/2,(h-side)/2,side,side,false);
                    value=reader.decode(new BinaryBitmap(new HybridBinarizer(y))).getText();
                }catch(ReaderException|RuntimeException ignored){}finally{reader.reset();}
                String result=value;
                runOnUiThread(()->{
                    if(cam!=camera||!resumed)return;
                    if(result!=null){
                        Uri u=Uri.parse(result);
                        if("http".equals(u.getScheme())&&u.getPort()==8777&&"/pair".equals(u.getPath())&&u.getHost()!=null
                           &&u.getHost().matches("(10[.]\\d{1,3}|192[.]168|172[.](1[6-9]|2[0-9]|3[01]))[.]\\d{1,3}[.]\\d{1,3}")
                           &&u.getFragment()!=null&&u.getFragment().matches("[0-9a-f]{48}")){
                            setResult(RESULT_OK,new Intent().setData(Uri.parse("vanicall://pair/"+u.getHost()+"/"+u.getFragment())));
                            release();finish();return;
                        }
                        hint.setText("Not a Vani code. Scan the QR on your Mac.");
                    }
                    preview.postDelayed(()->next(cam),65);
                });
            });
        });
    }
}
