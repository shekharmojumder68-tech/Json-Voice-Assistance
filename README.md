# Bangla voice assistant on ESP32 DevKit V1

Board e power dilei device shunte shuru kore jay — **kono button chapte hoy na**.
Mukhe prosno koro ("somoy koto", "kal abohawa kemon"), Bangla te uttor ashe,
tarpor nije abar shunte thake. Board off kora porjonto ei bhabe chole.
Sathe offline e somoy bola ar alarm.

---

## 1. Kivabe chole

**Session (mukhyo flow)**

1. Power on -> LED jole, "bolo, shunchi" clip baje, device shunte shuru kore.
   (`config.h` e `ALWAYS_ON 1` — tai button lagbe na.)
2. Mic e kotha bolo. VAD (voice detect) bujhe ney kokhon tumi shuru korle ar
   kokhon thamle — kono fixed time nei, jemon khushi bolo.
3. Audio backend e jay, Bangla uttor ashe, speaker e baje.
4. Tarpor **nije thekei** abar shunte thake — prosno majhkhane kichu chapte hoy na.
5. Ei bhabe cholte thake jotokhn na board er power off koro.

Teen ta switch `config.h` e:

| Switch | Mane |
|---|---|
| `ALWAYS_ON 1` (default) | power dilei listening; `0` korle ekbar button chaple session chalu |
| `SESSION_FOREVER 1` (default) | session nije kokhono bondho hoy na; `0` korle button e on/off |
| `SESSION_IDLE_OFF_MS 0` (default) | `600000` dile 10 minute kichu na bolle session bondho |

Session chalu thakleo dui ta jinish kaj kore: BOOT button chaple offline somoy
bole (session theme jay na), ar alarm nirdisto somoy hole baje.

Duita jinis mone rekho: (1) always-on mane ashe pasher kotha bolao cloud e jay
(privacy + data), ar (2) internet na thakle voice e somoy jiggesh korle uttor
asbe na — tokhon BOOT button chapo, oi ta offline clip theke somoy bole.

**Alarm (kotha bole)**

Session er modhye bolo: *"10:51 e alarm set koro"*, *"সকাল সাতটায় অ্যালার্ম দাও"*,
*"রাত ১০টা ৩০ মিনিটে অ্যালার্ম"* — backend theke somoy bujhe alarm set hoy ar
Bangla te confirm kore ("সকাল ১০টা ৫১ মিনিটে আলার্ম সেট করে দিয়েছি")।
Cancel: *"alarm bondho koro"*. Alarm bajle jotokhn na kono button chapo tokhon
porjonto baje (max 60 second).

**Alarm (voice chara, offline)**

- Session bondho thakle: BOOT button (GPIO 0) short press -> **puro ghontar por**
  alarm (23:20 -> 00:00), long press -> cancel
- Session chalu thakle: BOOT short press -> offline e somoy bole (alarm set korte
  hole kotha bolo, "10:51 e alarm" — ta backend kore dey)

**Sob kichu ek nojore**

| Kichu | Kivabe | Internet |
|---|---|---|
| Listening shuru | power on (button chara) | na |
| Prosno-uttor | Session er modhye kotha | **ha** |
| Nirdisto somoy er alarm | Session er modhye kotha | **ha** |
| Alarm cancel (voice) | "alarm bondho koro" | **ha** |
| Somoy bola | BOOT short press (session er bhitore o) | na |
| Alarm (puro ghonta) | BOOT short press | na |
| Alarm cancel | BOOT long press | na |
| Nijer naam | Session e "tomar naam ki" | ha |
| Offline keyword (3 ta) | Edge Impulse model thakle | na |

---

## 2. ESP32 DevKit V1 e ki cholbe, ki cholbe na

Haan, ei sob ei board e cholbe — karon kaj ta bhag kora: **bujhne** (STT) ar
**bolar** (TTS) kaj backend e hoy, ESP32 shudhu audio ney-dey. Board er RAM 520 kB,
PSRAM nei, tai recording sorasori LittleFS e stream hoy, RAM e jome na.

Ja ei board e **hobe na** (hardware er limit, code er na):

- Puro Bangla kotha **offline** bujha — model onek boro. Offline e fixed 3 ta
  keyword (Edge Impulse), ba button.
- **Always-on wake word** ("oi Tuku") — oi jonno ESP32-S3 + PSRAM lagbe.
- Streaming ASR (kotha bolte boltei text) — ei board e turn-by-turn, proti uttor
  e ~2-4 second lag.

Session er proti turn e ekta chhoto WAV upload hoy (~100 kB), tai data khub kom
lage, kintu internet chara online session cholbe na.

---

## 2b. Library API check (ami library source dekhe verify korechi)

Arduino toolchain ei sandbox e nei, tai compile korte parini. Kintu je library
API gulo code e use korechi, segulo asol library source e dekhe miliye niyechi:

| Je ta use korechi | Library | Result |
|---|---|---|
| `audio_tools::I2SStream` + `I2SConfig` | arduino-audio-tools | ache, `namespace audio_tools` |
| `cfg.port_no / pin_bck / pin_ws / pin_data` | arduino-audio-tools | ache (I2SConfigESP32) |
| `begin(cfg)` / `end()` / `readBytes()` | arduino-audio-tools | ache |
| `Audio(i2sPort = I2S_NUM_0)` | ESP32-audioI2S | ache — speaker I2S0, mic I2S1, clash nei |
| `setPinout(BCLK, LRC, DOUT)`, `setVolume`, `isRunning`, `connecttoFS(FS&, path)` | ESP32-audioI2S | signature mile geche |
| `sendRequest("POST", Stream*, size)` | arduino-esp32 HTTPClient | ache |
| `writeToStream(Stream*)` | arduino-esp32 HTTPClient | ache |

**Ekta asol bug dhora porechilo ar thik kora hoyeche:** audio-tools er
`I2SConfig` er default `rx_tx_mode` holo `RXTX_MODE`, jekhane `pin_data` **output**
pin hisebe dhora hoy — mic er jonno `pin_data` input hote hobe, nahole recording e
kichu dhora porto na. Ekhon `cfg.rx_tx_mode = audio_tools::RX_MODE;` boshano ache.

## 2c. RAM: 512 KB e cholbe? (hna, hisab ta emon)

ESP32 DevKit V1 e **520 KB SRAM** (mane 512 KB), ar alada **4 MB flash**. Code ar
clips flash e thake, RAM e shudhu cholti obosthar jinish.

| Jinish | RAM |
|---|---|
| WiFi + TCP/IP stack chalu thakle | ~40-60 KB |
| Baki app er jonno free heap (typical) | **~100-150 KB** |
| Ei project er recording | **~1 KB** (512-byte chunk, sorasori LittleFS e stream) |
| Playback buffer (ESP32-audioI2S) | ~4-8 KB |
| HTTP request/response | ~2-4 KB (plain HTTP, TLS nei) |
| WAV header + mono buffer | ~1 KB |

Tai proti turn e extra **~5-10 KB** i lage. Karon ekhane kono boro buffer nei:

- 4 second er audio RAM e rakhle 128 KB lagto (16 kHz x 16-bit x 4s) — WiFi er
  sathe oi ta ar thakto na. Tai recording file e stream hoy.
- **TLS/HTTPS use kora hoyni** — seta 30-50 KB kheye jeto. Backend ta LAN e plain
  HTTP, tai problem nei (internet er upor diye pathate hole HTTPS lagbe, tokhon
  RAM tight hobe).

Ja ei RAM e **hobe na**: on-device speech recognition model, 10+ second audio
buffer, HTTPS + streaming ek sathe.

**Live dekho:** proti uttor er por serial monitor e ei line ta ashbe —
`ram: free=112340 maxblock=110580`. `free` 25 KB er niche namle board nije
restart ney ar session ta **nijei abar chalu** kore (button lage na, RTC memory
te flag rakha ache).

## 3. Wiring

Sob kichu 3.3V (amp 5V), GND common.

| Module | Module pin | ESP32 pin |
|---|---|---|
| INMP441 | VDD | 3V3 |
| INMP441 | GND | GND |
| INMP441 | L/R | GND (left channel) |
| INMP441 | SCK | GPIO 26 |
| INMP441 | WS | GPIO 25 |
| INMP441 | SD | GPIO 34 |
| MAX98357A | VIN | 5V (VIN pin) |
| MAX98357A | GND | GND |
| MAX98357A | BCLK | GPIO 27 |
| MAX98357A | LRC | GPIO 33 |
| MAX98357A | DIN | GPIO 22 |
| MAX98357A | OUT+ / OUT- | Speaker + / - (4Ω 3W) |
| Push button | leg 1 | GPIO 4 |
| Push button | leg 2 | GND |
| Buzzer (optional) | + | GPIO 23 |

BOOT button board e agei ache (GPIO 0), alada kichu lagbe na. Pin bodlate chaile
sudhu `config.h`. GPIO 34/35 input-only — mic data er jonno thik. GPIO 6-11 flash
er, chhoyo na.

---

## 4. Software (Arduino IDE)

1. Board manager: **esp32 by Espressif** (v3.x). Board: *ESP32 Dev Module*.
2. Partition scheme: **Huge APP (3MB No OTA / 1MB SPIFFS)**. WiFi + HTTP +
   audio library mile app 1.2MB er beshi hote pare, tai default scheme e
   "sketch too big" ashle ei ta nao (tahole clips MP3 koro, ~100 kB, 1MB e aaram
   se dhukbe).
3. Libraries: `arduino-audio-tools` (mic), `ESP32-audioI2S` (playback).
4. `config.h` e WiFi ar backend IP boro.
5. Clips banao (section 5), tarpor sketch + filesystem upload.

Backend ar ESP32 ek e WiFi te thakbe; `config.h` e `BACKEND_URL` e computer er
LAN IP dao (`http://192.168.1.50:8000/ask`, `BACKEND_USE_TLS 0`) — `localhost`
kaj korbe na।

**Laptop chara chalate?** Backend ta internet e host koro — `deploy/README-cloud.md`
dekho (Render / Fly.io / VPS)। Tarpor `BACKEND_URL` e oi `https://...` URL ta dao
ar `DEVICE_KEY` dui dik e ek e rakho। ESP32 er ar kono computer lagbe na, WiFi ar
internet holei cholbe।

---

## 5. Offline clips — board nijei niye ney

Offline e TTS cholbe na, tai Bangla bakyo gulo **age theke** LittleFS e thakte hobe.
Ekhon oi kaj ta board nijei kore: first boot e (WiFi + internet thakle) se
backend er `GET /clips.bin` theke sob clip (83 ta) download kore flash e likhe
dey, tarpor `/clips/.ok` marker boshay — porer bar ar download kore na.

- Server dike clip gulo Sarvam TTS diye **ekbar** banano hoy (memory te cache), ar
  ffmpeg thakle 32 kbps MP3 e convert kore (~100 kB total)। Tai tomar PC te Python
  ba LittleFS upload **kono i dorkar nei**.
- Server e ffmpeg na thakle WAV pathabe (~1.3 MB) — 1 MB LittleFS e seta dhukbe na,
  tai `deploy/Dockerfile` e ffmpeg deya ache.
- Nam clip ta server er `ASSISTANT_NAME_BN` env var theke ashe (default `জেসন`)।

**Alternative (chaile):** nijer PC theke clip banate o paro —

```bash
pip install httpx
export SARVAM_API_KEY=sk_...
python tools/make_clips.py --name জেসন
```

tarpor `data/` folder ta LittleFS e upload koro (`arduino-littlefs-upload`)। Dui
upay e ek e clip, ekta i chalu rakho।

## 5a. Uttor er majhe kotha bolo (barge-in)

Uttor cholte thakle tumi kotha shuru korle oi ta theme jay, ar tomar notun prosno
shona shuru kore:

- **Button chapo** → sathe sathe theme jay (ei ta 100% nirbhorjoggo)।
- **Mukhe kotha bolo** → energy-based barge-in: playback er somoy mic khola thake,
  ar tomar awaj speaker er echo level er cheye `BARGE_IN_FACTOR` (2.5x) beshi hole
  250 ms por playback theme jay।
- Theme jawar sathe **pre-roll**: oi 400 ms audio buffer kore rakha hoy, tai tomar
  prothom shobdo ta hariye jay na — notun recording oi khane theke shuru hoy।

**Saf kotha:** classic ESP32 e **echo cancellation (AEC) nei**, tai ei ta
"energy based" — perfect na। Speaker er awaj beshi hole device nijer awaj e
theme jete pare, ba dure theke bola kotha na dhore। Tuning:

| Switch | Kaj |
|---|---|
| `BARGE_IN 0` | barge-in puro bondho (button stop theke jabe) |
| `BARGE_IN_FACTOR` | barhao (3.5) jodi device nijei theme jay; komao (1.8) jodi tomar kotha na dhore |
| `BARGE_IN_MIN_RMS` | ghum bhulote barhao, chhoto ghore komao |
| `PREROLL_MS` | 400 → 300 dile 3 kB RAM bache, kintu prothom shobdo ektu kete jete pare |

`BARGE_IN_MIN_RMS` ta `MIC_GAIN` er upor nirbhor kore — mic gain 4 korle oi ta o
(~1800) barhao।

## 5b. Speed — koto fast, ar keno 1 second e hobe na

**Saf kotha:** tomar kotha thamar por 1 second e uttor asha sombhob na. Karon
dhara ta ei rokom (cloud STT + LLM + TTS):

| Dhap | Somoy | Komano jay? |
|---|---|---|
| Tumi kotha thamle → VAD bujhe ney | **0.35 s** (`SILENCE_MS`) | 0.25 s porjonto, kintu kotha majhkhane kete jabe |
| WAV upload (TLS, ~100 kB) | 0.15-0.3 s | ha — session reuse kora hoyeche |
| Sarvam **STT** (saarika, Bangla) | **0.4-0.8 s** | na — streaming STT nei |
| LLM prothom bakyo/clause | 0.25-0.5 s | ha — stream + chhoto uttor |
| TTS prothom clause | 0.3-0.5 s | ha — clause dhore shuru |
| MP3 download (~3-8 kB) | 0.05-0.1 s | ha — MP3 |

Mane realistically **~1.2-1.8 s** first awaj (age chilo ~2.5-4 s)। 1 second er
niche jete hole STT ta local/streaming korte hobe — oi ta ei board e hobe na।

**Ja ja kora hoyeche (sob test kora):**

| Ki chilo | Ki kora hoyeche |
|---|---|
| Proti prosno te TLS handshake (300-700 ms) | session reuse (`setReuse(true)` + persistent client), 2 bar retry |
| Puro uttor shesh hole tarpor ek TTS | LLM stream → prothom **clause** shesh holei TTS, bakyo gulo parallel |
| Uttor WAV 32 kB/s | 32 kbps **MP3** raw frames (~8x choto), protita bakyo alada encode hoy |
| Silence o STT e jeto | backend e **leading/trailing silence trim** kore pathay |
| Kotha shesh dhora 500 ms | **350 ms** |
| Prothom prosno te DNS+TLS+server wake | session shuru tei **prewarm** (`GET /health`, socket reuse) |
| Lomba uttor | `max_tokens` 200 → **120**, temperature 0.2 |

Server er nijer overhead (Sarvam ba network chara) test e **~200-220 ms** paoa
geche — mane tomar puro somoy ta STT+LLM+TTS+network er modhye jay।

Aro komate chaile: `SILENCE_MS 250`, backend e `CLAUSE_MIN` 18, ar Render er
region ta India er kache rakho (Singapore ekhon `render.yaml` e ache)।

## 6. Backend

```bash
cd backend
pip install -r requirements.txt
export SARVAM_API_KEY=sk_...
uvicorn main:app --host 0.0.0.0 --port 8000
```

Test:

```bash
curl http://localhost:8000/health
curl -o reply.wav "http://localhost:8000/tts?text=আমার নাম জেসন"
```

Pipeline: `WAV -> STT (saarika:v2.5, bn-IN) -> sarvam-m -> TTS (bulbul:v2) -> WAV`.

Alarm er jonno backend e alada kichu korte hoy na — STT text theke somoy ber kore
(`extract_time`), na parle LLM ke diye, tarpor header e pathiye dey:

```
X-Intent: set_alarm | cancel_alarm | none
X-Alarm-Epoch: 1763...   (unix second, firmware eta diye alarm boshay)
X-Alarm-HHMM: 1051
X-Transcript / X-Reply: URL-encoded log
```

Ei karone firmware e kono JSON parser nei. Notun kono bhasha/somoy er dhoron
add korte chaile `extract_time` er `WORD2NUM` ar `PM_WORDS`/`AM_WORDS` dekho.

Env var: `STT_MODEL`, `LLM_MODEL`, `TTS_MODEL`, `TTS_SPEAKER`, `LANG_CODE`,
`TTS_SAMPLE_RATE`, `TIMEZONE`, `SYSTEM_PROMPT`.

---

## 6b. Nijei test koro (Sarvam key chara)

Backend er puro flow ta ekta fake Sarvam server diye test kora jay — key lage na:

```bash
pip install fastapi uvicorn httpx
python tests/e2e_test.py
```

Eta dui ta asol HTTP server tule (`:8100` fake Sarvam, `:8200` backend) ar ESP32
je bhabe kotha bole, oi bhabe i drive kore — 14 ta check: device key (401/400),
time intent (server ghori), alarm intent (epoch header), streamed answer → MP3,
Bangla guard, 83-clip bundle + parse + cache, `/tts` preview।

## 7. Tuning (prothom din e ei dui ta dekho)

- **Kotha bujhche na / session e kichu hocche na** -> `VAD_THRESHOLD` (default 350)
  komao, jemon 200. Fan er awaj beshi hole barhao, 600-800.
- **Proti bar shobdo shuru te kete jacche** -> `SILENCE_MS` barhao (700 -> 1000).
- **Lomba bakyo majhkhane kete jacche** -> `MAX_UTTER_MS` barhao (8000 -> 12000).
- **Awaj kom** -> `MIC_GAIN` 2 -> 4, ar `SPK_VOLUME` barhao.
- Serial monitor e `captured ... bytes (1)` ashle mane speech dhora poreche,
  `(0)` ashle VAD threshold er byapar.

---

## 8. Jhamela hole

| Lakhan | Karon / samadhan |
|---|---|
| Serial e "clip missing" | Filesystem upload hoyni, ba clip name milchena |
| Session e "internet nei" bole | Backend IP / WiFi thik ache kina, `curl /health` dekho |
| Awaj ashe na kintu serial thik | MAX98357A 5V e dio, speaker polarity dekho |
| Recording e sudhu noise | INMP441 L/R pin GND e nei, ba SCK/WS ulta |
| Nije nijer uttor shune abar uttor dicche | mic ar speaker ke dure rakho, volume komao, ba `VAD_THRESHOLD` barhao |
| Kotha bolchi kintu kichu hocche na | serial e `captured ... bytes (1)` ashche kina dekho; `(0)` hole `VAD_THRESHOLD` komao (350 -> 200) |
| Backend 200 kintu nirjib | `SARVAM_API_KEY` nei, ba `reply.wav` size 0 |
| `http begin failed` | `BACKEND_HOST` e hostname na diye LAN IP dao |
| Alarm bajena | Ekbar WiFi te NTP sync lage; BOOT press e serial e "alarm: HH:MM" dekho |
| Alarm somoy bhul | Bolo "সকাল/রাত" shoho, jemon "রাত ১০টা ৩০ মিনিটে" |
| Time 5:30 ghonta ulta | `setenv("TZ", "IST-5:30", 1)` — onno desh hole bodlao |

---

## 9. Feature list (numbered)

1. Ek button press e session chalu, board off porjonto cholte thake
1b. Uttor er majhe kotha bolle theme jay ar notun prosno shune (barge-in + pre-roll)
2. VAD diye kotha dhora: kokhon bola shuru, kokhon thamlo — fixed time nei
3. Bangla prosno-uttor (cloud STT + LLM + TTS)
4. Kotha bole nirdisto somoy er alarm ("10:51 e alarm")
5. Kotha bole alarm cancel
6. Alarm bajle button chapo porjonto baje
7. Offline somoy bola (main button long press)
8. Offline alarm puro ghontar por (BOOT short press) + cancel (BOOT long)
9. Nijer naam bola
10. Internet na thakle "internet nei" bole, device hang kore na
11. NTP ekbar sync, tarpor offline ghori cholte thake
12. WiFi auto reconnect
13. Offline 3-keyword voice (Edge Impulse model — optional)
14. Sob setting ek file e (`config.h`)
15. LittleFS clip, mp3 preferred / wav fallback
16. Memory-safe recording (PSRAM chara o cholbe)
17. Backend `/health` ar `/tts` test endpoint
18. Model/speaker/language/timezone env var diye switch
19. Ek command e sob Bangla clip generate
20. Arduino IDE + PlatformIO duitai

Baki (chaile add korbo): snooze, ekadhik alarm, volume button, streaming TTS
(latency ~1.5s), always-on wake word (S3 lagbe), backend chara local LLM.
