# Laptop chara: backend cloud e rakho

Tumi chao ESP32 chhara onno kichu na — na laptop, na phone. Setar jonno ekta i
kaj: backend ta internet e host koro, ar ESP32 sekhane HTTPS e kotha bolbe.
Deploy korte ekbar computer lagbe (ota "banano" r kaj), tarpor ar lagbe na —
board shudhu WiFi + internet niye cholbe.

---

## 1. Kon host?

| Host | Free? | Always on? | Note |
|---|---|---|---|
| **Render** | haan | na — 15 min idle e ghumay | free te first request 30-50s; `/health` e 10 min por por ping dile thik |
| **Fly.io** | choto free allowance | haan (`min_machines_running = 1`) | card lagte pare; ei ta voice er jonno bhalo |
| **VPS** (DigitalOcean/Hetzner/Contabo, ~₹350-500/mash) | na | haan | sob theke bharosayoggo, ekbar set kore dile bhulbe |
| **Hugging Face Space (Docker)** | **na** — Docker/Gradio Space ekhon PRO lagbe | — | static Space free, kintu Python cholbe na |

Voice assistant er jonno **Fly.io ba VPS** bhalo, karon cold start thakle prothom
prosnor uttor fail korbe.

---

## 2. Deploy (Render, sob theke sohoj)

1. Ei folder ta (puro repo) GitHub e push koro (private repo o cholbe).
2. Render dashboard -> **New > Blueprint** -> repo select koro. `deploy/render.yaml`
   khuje nibe.
3. Du ta secret bosao (git e kokhono na):
   - `SARVAM_API_KEY` = tomar Sarvam key
   - `DEVICE_KEY` = ekta lomba random string, jemon `openssl rand -hex 24`
4. Deploy shesh hole URL pabe: `https://bangla-voice-backend.onrender.com`
5. Test (browser e o hobe):
   - `https://<url>/health` -> `{"ok":true,"key_set":true,"device_key_set":true}`
   - `https://<url>/tts?text=আমার নাম জেসন` -> WAV baje (Sarvam TTS check)
   - `https://<url>/clips.bin?key=<DEVICE_KEY>` -> ~100 kB file download hoy
     (83 ta Bangla clip; board o ei jinis ta i ney, header diye)
6. Free tier er ghum bhulote `https://cron-job.org` (ba UptimeRobot free) diye
   proti 10 minute e `https://<url>/health` e ping dao — kintu **shudhu sokale
   7:00 theke rat 11:00** porjonto. Karon Render free te mash e 750 instance-hour
   dey, ar 24/7 ping korle 744 ghonta kheye jay (mash shesh e suspend hote pare).
   16 ghonta/din dile ~496 ghonta lage, aaram se bache.

## 3. Deploy (Fly.io, always on)

```bash
fly launch --no-deploy --copy-config --name bangla-voice-backend
fly secrets set SARVAM_API_KEY=sk_... DEVICE_KEY=$(openssl rand -hex 24)
fly deploy
curl https://bangla-voice-backend.fly.dev/health
```

## 4. Deploy (nijer VPS)

```bash
sudo apt update && sudo apt install -y python3-venv ffmpeg
git clone <tomar-repo> /opt/bangla-voice && cd /opt/bangla-voice/backend
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
sudo tee /etc/systemd/system/bangla-voice.service >/dev/null <<'EOF'
[Unit]
Description=Bangla voice backend
After=network.target

[Service]
WorkingDirectory=/opt/bangla-voice/backend
Environment=SARVAM_API_KEY=sk_...
Environment=DEVICE_KEY=change-me
ExecStart=/opt/bangla-voice/backend/venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl enable --now bangla-voice
```

Tarpor nginx + Let's Encrypt diye `https://` koro (Caddy hole ek line e hoy)।
`http://` o cholbe, tokhon firmware e `BACKEND_USE_TLS 0` koro — kintu public
internet e HTTP mane sob audio plain text e jay, tai HTTPS i nao.

---

## 5. Firmware e URL ta bosao

`firmware/esp32_bangla_assistant/config.h`:

```c
#define BACKEND_URL     "https://bangla-voice-backend.fly.dev/ask"
#define BACKEND_USE_TLS 1
#define DEVICE_KEY      "jei-string-ta-server-e-diyecho"
```

Tahole ESP32 er ar kono computer er dorkar nei — WiFi ar internet holei cholbe.
WiFi password o `config.h` e compile time e boshano, tai phone diye configure
korte hoy na.

---

## 6. Duita jinis mone rekho

1. **Public URL mane keu o hit korte pare.** Tai `DEVICE_KEY` obossoi set koro —
   na hole keu tomar Sarvam credit kharch kore dite pare. Server e `DEVICE_KEY`
   set na thakle check ta bondho thake (LAN er jonno).
2. **TLS er RAM kharch:** HTTPS handshake ~40 kB heap ney. Tomar 512 kB board e
   free heap ~120-180 kB thake, tai hoy — kintu `setInsecure()` use korle
   certificate verify hoy na (encryption thake)। Host er root CA
   `BACKEND_CA_CERT` e paste korle verification o hobe.
