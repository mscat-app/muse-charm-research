// Muse Gadget Relay: an Android tablet plays the Bluetooth part of Muse Gadget SDK pairing
// for a Mac that runs the SDK's own Python pairing logic (gadget/mac_setup/relay_pair.py).
//
// The tablet only relays bytes. It advertises the Link setup service the way the SDK's
// Linux gadget does (flags, the 128-bit setup service UUID, manufacturer data FF FF 00;
// the name MuseGadgetXXXXXX in the scan response), hosts the RX/TX characteristics, and
// pipes them to the Mac over one TCP connection on the home network. All crypto, the SDK
// token and the saved pairing stay on the Mac; nothing is written on the tablet.
//
// Line protocol (UTF-8, one line each), the same as the macOS helper MuseSetupPeripheral.swift:
//   tablet -> Mac:  HELLO relay-1 | STATE <n> | ADV ok | ADV err <msg> | SUB <mtu> | MTU <mtu>
//                   UNSUB | W <hex> | LOG <text>
//   Mac -> tablet:  NAME MuseGadgetXXXXXX (first) | N <hex> (notify on TX) | D <ms> (drop the
//                   phone after ms) | Q (stop)
package local.museling.gadgetrelay;

import android.Manifest;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattDescriptor;
import android.bluetooth.BluetoothGattServer;
import android.bluetooth.BluetoothGattServerCallback;
import android.bluetooth.BluetoothGattService;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.le.AdvertiseCallback;
import android.bluetooth.le.AdvertiseData;
import android.bluetooth.le.AdvertiseSettings;
import android.bluetooth.le.BluetoothLeAdvertiser;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelUuid;
import android.text.InputType;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.Date;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    static final UUID SETUP_SERVICE = UUID.fromString("7fdd3d1c-38ea-46cf-8b46-314ecf5f240c");
    static final UUID RX = UUID.fromString("4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01");
    static final UUID TX = UUID.fromString("d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c");
    static final UUID CCCD = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb");
    static final int PAIRED_FLAG_COMPANY_ID = 0xFFFF;
    static final int PORT = 8769;

    final Handler ui = new Handler(Looper.getMainLooper());
    // every write to the Mac goes through one background thread, in order (no network on the UI thread)
    final ExecutorService macOut = Executors.newSingleThreadExecutor();
    TextView status, logView;
    EditText hostField;
    ScrollView scroll;

    // relay state (guarded by this)
    Socket sock;
    OutputStream out;
    volatile boolean running;
    BluetoothManager bm;
    BluetoothAdapter adapter;
    BluetoothLeAdvertiser advertiser;
    BluetoothGattServer server;
    BluetoothGattCharacteristic tx;
    BluetoothDevice phone;
    int mtu = 23;
    byte[] lastValue = new byte[0];
    final ArrayDeque<byte[]> pending = new ArrayDeque<>();
    boolean sending;
    String originalName;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        TextView title = new TextView(this);
        title.setText("Muse Gadget Relay（ペアリングの中継）");
        title.setTextSize(22);
        root.addView(title);
        TextView hint = new TextView(this);
        hint.setText("Mac の住所（Mac で pair_android.sh を動かしてから「開始」）");
        root.addView(hint);
        hostField = new EditText(this);
        hostField.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        SharedPreferences prefs = getPreferences(Context.MODE_PRIVATE);
        hostField.setText(prefs.getString("host", Config.MAC_HOST));
        root.addView(hostField);
        LinearLayout row = new LinearLayout(this);
        Button start = new Button(this);
        start.setText("開始");
        start.setOnClickListener(v -> startRelay());
        Button stop = new Button(this);
        stop.setText("停止");
        stop.setOnClickListener(v -> stopRelay("停止しました"));
        row.addView(start);
        row.addView(stop);
        root.addView(row);
        status = new TextView(this);
        status.setTextSize(18);
        root.addView(status);
        scroll = new ScrollView(this);
        logView = new TextView(this);
        logView.setTextSize(12);
        scroll.addView(logView);
        root.addView(scroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(root);

        bm = (BluetoothManager) getSystemService(Context.BLUETOOTH_SERVICE);
        adapter = bm == null ? null : bm.getAdapter();
        if (adapter == null) {
            setStatus("この端末には Bluetooth がありません");
        } else if (!adapter.isEnabled()) {
            setStatus("Bluetooth をオンにしてください");
        } else if (adapter.getBluetoothLeAdvertiser() == null || !adapter.isMultipleAdvertisementSupported()) {
            setStatus("× この端末は Bluetooth の『電波を出す役』に対応していません");
        } else {
            setStatus("○ この端末は対応しています。Mac の準備ができたら「開始」");
        }
        askPermissions();
    }

    void askPermissions() {
        if (Build.VERSION.SDK_INT >= 31) {
            String[] p = {Manifest.permission.BLUETOOTH_ADVERTISE, Manifest.permission.BLUETOOTH_CONNECT};
            for (String s : p) {
                if (checkSelfPermission(s) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(p, 1);
                    return;
                }
            }
        }
    }

    boolean hasPermissions() {
        if (Build.VERSION.SDK_INT < 31) return true;
        return checkSelfPermission(Manifest.permission.BLUETOOTH_ADVERTISE) == PackageManager.PERMISSION_GRANTED
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
    }

    void setStatus(String s) { ui.post(() -> status.setText(s)); }

    void log(String s) {
        String line = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date()) + " " + s + "\n";
        ui.post(() -> {
            logView.append(line);
            scroll.post(() -> scroll.fullScroll(ScrollView.FOCUS_DOWN));
        });
    }

    // ---------------------------------------------------------------- Mac link
    void send(String line) {
        final byte[] bytes = (line + "\n").getBytes(StandardCharsets.UTF_8);
        macOut.execute(() -> {
            OutputStream o;
            synchronized (MainActivity.this) { o = out; }
            if (o == null) return;
            try {
                o.write(bytes);
                o.flush();
            } catch (Exception e) {
                log("Mac への送信に失敗: " + e);
            }
        });
    }

    void startRelay() {
        if (running) { log("すでに動いています"); return; }
        if (adapter == null || !adapter.isEnabled()) { setStatus("Bluetooth をオンにしてください"); return; }
        if (!hasPermissions()) { askPermissions(); setStatus("「付近のデバイス」の許可が必要です"); return; }
        final String host = hostField.getText().toString().trim();
        getPreferences(Context.MODE_PRIVATE).edit().putString("host", host).apply();
        running = true;
        setStatus("Mac につないでいます…");
        new Thread(() -> {
            try {
                Socket s = new Socket();
                s.connect(new InetSocketAddress(host, PORT), 5000);
                s.setTcpNoDelay(true);
                synchronized (this) { sock = s; out = s.getOutputStream(); }
                send("HELLO relay-1 sdk=" + Build.VERSION.SDK_INT + " model=" + Build.MODEL.replace(' ', '_'));
                log("Mac につながりました");
                BufferedReader in = new BufferedReader(new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
                String line;
                while (running && (line = in.readLine()) != null) handleMac(line);
                stopRelay("Mac との接続が終わりました");
            } catch (Exception e) {
                log("Mac につながりません: " + e);
                stopRelay("× Mac につながりません（住所と、Mac 側が待っているかを確認）");
            }
        }, "mac-link").start();
    }

    void handleMac(String line) {
        if (line.startsWith("NAME ")) {
            String name = line.substring(5).trim();
            ui.post(() -> startBle(name));
        } else if (line.startsWith("N ")) {
            byte[] data = unhex(line.substring(2).trim());
            if (data != null) ui.post(() -> notifyPhone(data));
        } else if (line.startsWith("D ")) {
            long ms = 0;
            try { ms = Long.parseLong(line.substring(2).trim()); } catch (NumberFormatException ignored) {}
            ui.postDelayed(this::dropPhone, ms);
        } else if (line.equals("Q")) {
            stopRelay("ペアリングの中継が終わりました");
        }
    }

    // ---------------------------------------------------------------- BLE
    void startBle(String name) {
        try {
            originalName = adapter.getName();
            if (name.startsWith("MuseGadget") && !name.equals(originalName)) {
                adapter.setName(name);   // the scan response carries the adapter name
                log("Bluetooth の名前を一時的に " + name + " にしました（元: " + originalName + "）");
            }
            send("STATE " + adapter.getState());
            server = bm.openGattServer(this, gattCallback);
            if (server == null) { send("ADV err no gatt server"); setStatus("× GATT サーバーを開けません"); return; }
            BluetoothGattService svc = new BluetoothGattService(SETUP_SERVICE, BluetoothGattService.SERVICE_TYPE_PRIMARY);
            BluetoothGattCharacteristic rx = new BluetoothGattCharacteristic(RX,
                    BluetoothGattCharacteristic.PROPERTY_WRITE | BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE,
                    BluetoothGattCharacteristic.PERMISSION_WRITE);
            tx = new BluetoothGattCharacteristic(TX,
                    BluetoothGattCharacteristic.PROPERTY_READ | BluetoothGattCharacteristic.PROPERTY_NOTIFY,
                    BluetoothGattCharacteristic.PERMISSION_READ);
            tx.addDescriptor(new BluetoothGattDescriptor(CCCD,
                    BluetoothGattDescriptor.PERMISSION_READ | BluetoothGattDescriptor.PERMISSION_WRITE));
            svc.addCharacteristic(rx);
            svc.addCharacteristic(tx);
            final String adName = name;
            pendingAdvertName = adName;
            server.addService(svc);   // advertising starts in onServiceAdded
        } catch (SecurityException e) {
            send("ADV err permission " + e.getMessage());
            setStatus("× Bluetooth の許可がありません");
        }
    }

    String pendingAdvertName;

    void startAdvertising() {
        advertiser = adapter.getBluetoothLeAdvertiser();
        if (advertiser == null) { send("ADV err no advertiser"); setStatus("× この端末は電波を出す役に対応していません"); return; }
        AdvertiseSettings settings = new AdvertiseSettings.Builder()
                .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
                .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
                .setConnectable(true)
                .setTimeout(0)
                .build();
        AdvertiseData data = new AdvertiseData.Builder()
                .setIncludeDeviceName(false)
                .setIncludeTxPowerLevel(false)
                .addServiceUuid(new ParcelUuid(SETUP_SERVICE))
                .addManufacturerData(PAIRED_FLAG_COMPANY_ID, new byte[]{0x00})
                .build();
        AdvertiseData scanResponse = new AdvertiseData.Builder()
                .setIncludeDeviceName(true)
                .setIncludeTxPowerLevel(false)
                .build();
        try {
            advertiser.startAdvertising(settings, data, scanResponse, advertiseCallback);
        } catch (SecurityException e) {
            send("ADV err permission " + e.getMessage());
        }
    }

    final AdvertiseCallback advertiseCallback = new AdvertiseCallback() {
        @Override public void onStartSuccess(AdvertiseSettings s) {
            send("ADV ok");
            log("電波を出しています: " + pendingAdvertName);
            setStatus("○ iPhone の Muse アプリで「" + pendingAdvertName + "」を選んでください");
        }
        @Override public void onStartFailure(int code) {
            send("ADV err code " + code);
            log("電波を出せません（エラー " + code + "）");
            setStatus("× 電波を出せません（エラー " + code + "）");
        }
    };

    final BluetoothGattServerCallback gattCallback = new BluetoothGattServerCallback() {
        @Override public void onServiceAdded(int st, BluetoothGattService service) {
            if (st == BluetoothGatt.GATT_SUCCESS) ui.post(MainActivity.this::startAdvertising);
            else send("ADV err add " + st);
        }

        @Override public void onConnectionStateChange(BluetoothDevice device, int st, int newState) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                phone = device;
                log("iPhone がつながりました");
                send("LOG phone connected");
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                log("iPhone が切れました");
                synchronized (MainActivity.this) { pending.clear(); sending = false; }
                phone = null;
                send("UNSUB");
            }
        }

        @Override public void onMtuChanged(BluetoothDevice device, int newMtu) {
            mtu = newMtu;
            send("MTU " + newMtu);
        }

        @Override public void onCharacteristicWriteRequest(BluetoothDevice device, int requestId,
                BluetoothGattCharacteristic c, boolean prepared, boolean responseNeeded, int offset, byte[] value) {
            if (RX.equals(c.getUuid()) && !prepared && offset == 0 && value != null) {
                send("W " + hex(value));
                if (responseNeeded) server.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, 0, null);
            } else if (responseNeeded) {
                server.sendResponse(device, requestId, BluetoothGatt.GATT_REQUEST_NOT_SUPPORTED, 0, null);
            }
        }

        @Override public void onDescriptorWriteRequest(BluetoothDevice device, int requestId,
                BluetoothGattDescriptor d, boolean prepared, boolean responseNeeded, int offset, byte[] value) {
            if (CCCD.equals(d.getUuid())) {
                boolean on = value != null && value.length > 0 && (value[0] & 0x01) != 0;
                phone = device;
                send(on ? "SUB " + mtu : "UNSUB");
                log(on ? "iPhone が受信を始めました（MTU " + mtu + "）" : "iPhone が受信をやめました");
            }
            if (responseNeeded) server.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, 0, null);
        }

        @Override public void onDescriptorReadRequest(BluetoothDevice device, int requestId, int offset,
                BluetoothGattDescriptor d) {
            server.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, 0, new byte[]{0, 0});
        }

        @Override public void onCharacteristicReadRequest(BluetoothDevice device, int requestId, int offset,
                BluetoothGattCharacteristic c) {
            byte[] v;
            synchronized (MainActivity.this) { v = lastValue; }
            if (offset > v.length) {
                server.sendResponse(device, requestId, BluetoothGatt.GATT_INVALID_OFFSET, offset, null);
                return;
            }
            byte[] part = new byte[v.length - offset];
            System.arraycopy(v, offset, part, 0, part.length);
            server.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, offset, part);
        }

        @Override public void onNotificationSent(BluetoothDevice device, int st) {
            synchronized (MainActivity.this) { sending = false; }
            ui.post(MainActivity.this::flushNotify);
        }
    };

    void notifyPhone(byte[] data) {
        synchronized (this) { pending.add(data); }
        flushNotify();
    }

    @SuppressWarnings("deprecation")
    void flushNotify() {
        byte[] next;
        synchronized (this) {
            if (sending || pending.isEmpty() || phone == null || server == null) return;
            next = pending.poll();
            lastValue = next;
            sending = true;
        }
        try {
            boolean ok;
            if (Build.VERSION.SDK_INT >= 33) {
                ok = server.notifyCharacteristicChanged(phone, tx, false, next) == 0;
            } else {
                tx.setValue(next);
                ok = server.notifyCharacteristicChanged(phone, tx, false);
            }
            if (!ok) {
                synchronized (this) { sending = false; pending.addFirst(next); }
                ui.postDelayed(this::flushNotify, 20);
            }
        } catch (SecurityException e) {
            synchronized (this) { sending = false; }
            log("通知の許可がありません");
        }
    }

    void dropPhone() {
        BluetoothDevice d = phone;
        if (d != null && server != null) {
            try { server.cancelConnection(d); } catch (SecurityException ignored) {}
        }
    }

    void stopRelay(String why) {
        boolean wasRunning = running;
        running = false;
        if (!wasRunning && server == null && advertiser == null) { setStatus(why); return; }
        ui.post(() -> {
            try {
                if (advertiser != null) advertiser.stopAdvertising(advertiseCallback);
                if (server != null) server.close();
                if (originalName != null && adapter != null && !originalName.equals(adapter.getName())) {
                    adapter.setName(originalName);
                    log("Bluetooth の名前を元に戻しました: " + originalName);
                }
            } catch (SecurityException ignored) {
            }
            advertiser = null;
            server = null;
            phone = null;
            originalName = null;
        });
        synchronized (this) {
            try { if (sock != null) sock.close(); } catch (Exception ignored) {}
            sock = null;
            out = null;
            pending.clear();
            sending = false;
        }
        setStatus(why);
        log(why);
    }

    @Override
    protected void onDestroy() {
        stopRelay("アプリを閉じました");
        super.onDestroy();
    }

    // ---------------------------------------------------------------- hex
    static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) sb.append(String.format(Locale.US, "%02x", x & 0xff));
        return sb.toString();
    }

    static byte[] unhex(String s) {
        if ((s.length() & 1) != 0) return null;
        byte[] out = new byte[s.length() / 2];
        for (int i = 0; i < out.length; i++) {
            int hi = Character.digit(s.charAt(2 * i), 16), lo = Character.digit(s.charAt(2 * i + 1), 16);
            if (hi < 0 || lo < 0) return null;
            out[i] = (byte) ((hi << 4) | lo);
        }
        return out;
    }
}
