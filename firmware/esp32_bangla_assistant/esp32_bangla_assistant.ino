/*
 * ESP32 DevKit V1 - Bangla voice assistant (offline + online)
 *
 * How you use it:
 *   - Press the main button once  -> session ON  (LED on, "bolo, shunchi")
 *     It keeps listening. You speak, it answers, then it listens again.
 *     Press the button once more  -> session OFF.
 *   - In the session, say "10:51 e alarm set koro" -> the backend works out
 *     the exact time and the alarm fires there. Say "alarm bondho koro" to cancel.
 *   - Hold the main button (>1.2s) -> tells the time offline, no internet needed.
 *   - BOOT button short -> alarm at the next full hour (offline, no voice needed)
 *     BOOT button long  -> cancel the alarm.
 *
 * See README.md for wiring, libraries and the flashing steps.
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <esp_sntp.h>        // IDF SNTP API (configTime() is not in every core version)
#include <LittleFS.h>
#include <Audio.h>          // schreibfaul1/ESP32-audioI2S  (speaker / playback)
#include <AudioTools.h>     // pschatzmann/arduino-audio-tools (mic recording)
#include "config.h"

#ifdef USE_KWS
#include "kws.h"            // your Edge Impulse wrapper, see kws.h.example
#endif

// ---------------------------------------------------------------- globals
Audio audio;                          // speaker side
audio_tools::I2SStream mic;           // microphone side

bool online = false;
bool micOpen = false;
bool sessionOn = false;
bool noNetWarned = false;
bool timeRequested = false;   // BOOT button pressed while a session runs
RTC_DATA_ATTR bool sessionWasOn = false;   // survives ESP.restart(), so we can resume
unsigned long lastWifiTry = 0;

bool alarmActive = false;
time_t alarmAt = 0;

const time_t TIME_VALID_AFTER = 1600000000;   // ~2020, i.e. NTP already synced

// ---------------------------------------------------------------- WAV helper
void writeWavHeader(File &f, uint32_t dataLen) {
  const uint32_t rate = REC_RATE;
  const uint16_t channels = 1;
  const uint16_t bits = 16;
  const uint32_t byteRate = rate * channels * bits / 8;
  const uint16_t blockAlign = channels * bits / 8;

  uint8_t h[44];
  uint32_t chunk = 36 + dataLen;
  uint32_t sub1 = 16;
  uint16_t fmt = 1;

  memcpy(h, "RIFF", 4);
  memcpy(h + 4, &chunk, 4);
  memcpy(h + 8, "WAVEfmt ", 8);
  memcpy(h + 16, &sub1, 4);
  memcpy(h + 20, &fmt, 2);
  memcpy(h + 22, &channels, 2);
  memcpy(h + 24, &rate, 4);
  memcpy(h + 28, &byteRate, 4);
  memcpy(h + 32, &blockAlign, 2);
  memcpy(h + 34, &bits, 2);
  memcpy(h + 36, "data", 4);
  memcpy(h + 40, &dataLen, 4);

  f.write(h, 44);
}

// ---------------------------------------------------------------- ntp
static bool ntpStarted = false;

void startNtp() {
  if (ntpStarted) return;
  esp_sntp_setoperatingmode(ESP_SNTP_OPMODE_POLL);
  esp_sntp_setservername(0, "pool.ntp.org");
  esp_sntp_init();
  ntpStarted = true;
  Serial.println("ntp started");
}

// ---------------------------------------------------------------- mic in
bool micStart() {
  if (micOpen) return true;
  audio_tools::I2SConfig cfg;
  cfg.sample_rate = REC_RATE;
  cfg.bits_per_sample = 16;
  cfg.channels = 2;                     // INMP441 sends 2 slots, we downmix
  cfg.port_no = 1;                      // I2S1 for mic, I2S0 for the speaker
  // default is RXTX_MODE, which uses pin_data as the OUTPUT pin - a mic would
  // then read nothing. RX_MODE makes pin_data the input.
  cfg.rx_tx_mode = audio_tools::RX_MODE;
  cfg.pin_bck = MIC_BCK;
  cfg.pin_ws = MIC_WS;
  cfg.pin_data = MIC_SD;
  mic.begin(cfg);
  micOpen = true;
  return true;
}

void micStop() {
  if (!micOpen) return;
  mic.end();
  micOpen = false;
}

// Reads one chunk of stereo audio, downmixes to mono, returns the RMS level.
int readChunk(int16_t *mono, size_t &frames) {
  int16_t stereo[512];                  // 256 frames
  size_t n = mic.readBytes((uint8_t *)stereo, sizeof(stereo));
  if (n < 4) {
    frames = 0;
    return 0;
  }
  frames = n / 4;
  int64_t sum = 0;
  for (size_t i = 0; i < frames; i++) {
    int32_t s = ((int32_t)stereo[2 * i] + (int32_t)stereo[2 * i + 1]) / 2;
    s *= MIC_GAIN;
    if (s > 32767) s = 32767;
    if (s < -32768) s = -32768;
    mono[i] = (int16_t)s;
    sum += (int32_t)mono[i] * (int32_t)mono[i];
  }
  if (!frames) return 0;
  return (int)sqrtf((float)sum / (float)frames);
}

bool buttonPressedNow() {
  return digitalRead(BTN_MAIN) == LOW || digitalRead(BTN_ALARM) == LOW;
}

// ---------------------------------------------------------------- capture
// Waits for you to start talking, records until you go quiet, writes a WAV.
//  1 = captured, 0 = nobody spoke, -1 = button pressed (stop the session)
int captureUtterance(const char *path) {
  File f = LittleFS.open(path, "w");
  if (!f) {
    Serial.println("cannot open record file");
    return 0;
  }
  writeWavHeader(f, 0);                 // placeholder, patched at the end
  micStart();

  int16_t mono[256];
  size_t frames = 0;
  bool speech = false;
  uint32_t dataLen = 0;
  uint32_t t0 = millis();
  uint32_t speechStart = 0;
  uint32_t lastVoice = 0;
  int result = 0;

  // you cut the last answer off: start from the audio we already heard
  uint32_t seeded = preRollFlush(f);
  if (seeded > 0) {
    dataLen += seeded;
    speech = true;                  // do not wait for the VAD again
    speechStart = t0;
    lastVoice = t0;
    Serial.printf("pre-roll: %u bytes of your first word kept\n", (unsigned)seeded);
  }

  while (true) {
#if SESSION_FOREVER == 0
    // only when the session is a toggle: a press ends it
    if (buttonPressedNow()) {
      result = -1;
      break;
    }
#endif
    // an alarm must be able to fire even while we sit here waiting for speech
    if (alarmActive && time(nullptr) >= alarmAt) {
      result = 0;
      break;
    }
    // BOOT button keeps working during a session: it asks for the time offline
    if (!speech) {
      static bool bootLatch = false;
      bool bootDown = (digitalRead(BTN_ALARM) == LOW);
      if (bootDown && !bootLatch) {
        bootLatch = true;
        timeRequested = true;
        result = 0;
        break;
      }
      if (!bootDown) bootLatch = false;
    }
    int rms = readChunk(mono, frames);
    if (!frames) {
      delay(2);
      continue;
    }
    uint32_t now = millis();

    if (!speech) {
      if (rms > VAD_THRESHOLD) {        // you started talking
        speech = true;
        speechStart = now;
        lastVoice = now;
        f.write((uint8_t *)mono, frames * 2);
        dataLen += frames * 2;
      } else if (now - t0 > WAKE_TIMEOUT_MS) {
        result = 0;                     // silence, go back to the outer loop
        break;
      }
    } else {
      f.write((uint8_t *)mono, frames * 2);
      dataLen += frames * 2;
      if (rms > VAD_THRESHOLD) lastVoice = now;
      if (now - lastVoice > SILENCE_MS) { result = 1; break; }
      if (now - speechStart > MAX_UTTER_MS) { result = 1; break; }
    }
  }

  micStop();
  uint32_t dataLenFinal = f.size() - 44;
  f.seek(0);
  writeWavHeader(f, dataLenFinal);
  f.close();

  Serial.printf("captured %u bytes (%d)\n", dataLenFinal, result);
  if (result == 1 && dataLenFinal < 3200) return 0;   // too short to be speech
  return result;
}

// ---------------------------------------------------------------- pre-roll
// The last PREROLL_MS of mic audio while the answer is playing. When you cut the
// answer off, this is prepended to your new question so the first word survives.
#define PREROLL_SAMPLES (REC_RATE * PREROLL_MS / 1000)

static int16_t preRollBuf[PREROLL_SAMPLES];
static size_t preRollPos = 0;
static size_t preRollFill = 0;
static bool preRollReady = false;

void preRollReset() {
  preRollPos = 0;
  preRollFill = 0;
  preRollReady = false;
}

void preRollPush(const int16_t *mono, size_t n) {
  for (size_t i = 0; i < n; i++) {
    preRollBuf[preRollPos] = mono[i];
    preRollPos = (preRollPos + 1) % PREROLL_SAMPLES;
    if (preRollFill < PREROLL_SAMPLES) preRollFill++;
  }
}

// writes the buffered audio into an open WAV file, oldest first
uint32_t preRollFlush(File &f) {
  if (!preRollReady || preRollFill == 0) return 0;
  int16_t chunk[128];
  size_t startIdx = (preRollPos + PREROLL_SAMPLES - preRollFill) % PREROLL_SAMPLES;
  size_t left = preRollFill;
  size_t readIdx = startIdx;
  uint32_t written = 0;

  while (left > 0) {
    size_t take = (left < 128) ? left : 128;
    for (size_t i = 0; i < take; i++) {
      chunk[i] = preRollBuf[(readIdx + i) % PREROLL_SAMPLES];
    }
    f.write((uint8_t *)chunk, take * 2);
    written += take * 2;
    readIdx = (readIdx + take) % PREROLL_SAMPLES;
    left -= take;
  }
  preRollReset();
  return written;
}

// ---------------------------------------------------------------- playback
void playFile(const String &path) {
  if (!LittleFS.exists(path)) {
    Serial.printf("clip missing: %s\n", path.c_str());
    return;
  }
  audio.connecttoFS(LittleFS, path.c_str());
  unsigned long start = millis();
  while (audio.isRunning() && millis() - start < 30000) {
    audio.loop();
    delay(1);
  }
}

// Plays a file, but stops early if you start talking (barge-in) or press the
// button. Returns true when it was interrupted.
bool playFileInterruptible(const String &path) {
  if (!LittleFS.exists(path)) {
    Serial.printf("clip missing: %s\n", path.c_str());
    return false;
  }

  audio.connecttoFS(LittleFS, path.c_str());

#if BARGE_IN
  micStart();                       // listen while the speaker talks (no AEC here)

  int16_t mono[256];
  size_t frames = 0;
  float baseline = 0;
  bool warm = false;
  unsigned long loudSince = 0;
  bool interrupted = false;

  while (audio.isRunning()) {
    audio.loop();

    if (digitalRead(BTN_MAIN) == LOW) {      // button always wins
      interrupted = true;
      break;
    }

    int rms = readChunk(mono, frames);
    if (frames) {
      preRollPush(mono, frames);
      if (!warm) {
        baseline = (float)rms;
        warm = true;
      }
      // slow follower tracks the echo level of our own voice
      baseline = baseline * 0.95f + (float)rms * 0.05f;

      if (rms > BARGE_IN_MIN_RMS && (float)rms > baseline * BARGE_IN_FACTOR) {
        if (loudSince == 0) {
          loudSince = millis();
        } else if (millis() - loudSince > BARGE_IN_MS) {
          interrupted = true;
          break;
        }
      } else {
        loudSince = 0;
      }
    }
    delay(1);
  }

  micStop();
  if (interrupted) {
    audio.stopSong();
    preRollReady = true;            // keep what we heard, it is the new question
    Serial.println("answer interrupted");
  } else {
    preRollReset();
  }
  return interrupted;
#else
  unsigned long start = millis();
  while (audio.isRunning() && millis() - start < 30000) {
    audio.loop();
    if (digitalRead(BTN_MAIN) == LOW) {
      audio.stopSong();
      return true;
    }
    delay(1);
  }
  return false;
#endif
}

// prefer the small .mp3 clip, fall back to .wav
String clipPath(const char *base) {
  String mp3 = String("/clips/") + base + ".mp3";
  if (LittleFS.exists(mp3)) return mp3;
  return String("/clips/") + base + ".wav";
}

void sayClip(const char *base) {
  playFile(clipPath(base));
}

// ---------------------------------------------------------------- offline
void sayTime() {
  time_t now = time(nullptr);
  if (now < TIME_VALID_AFTER) {
    sayClip("no_time");
    return;
  }
  struct tm t;
  localtime_r(&now, &t);
  int h = t.tm_hour % 12;
  if (h == 0) h = 12;

  char buf[8];
  sayClip("now");
  snprintf(buf, sizeof(buf), "h%02d", h);
  sayClip(buf);
  sayClip("ta");
  snprintf(buf, sizeof(buf), "m%02d", t.tm_min);
  sayClip(buf);
  sayClip("minute");
}

void sayName() {
  sayClip("name");
}

void printAlarm() {
  if (!alarmActive) {
    Serial.println("alarm: off");
    return;
  }
  struct tm t;
  time_t when = alarmAt;
  localtime_r(&when, &t);
  Serial.printf("alarm: %02d:%02d\n", t.tm_hour, t.tm_min);
}

// offline fallback: alarm at the next full hour (23:20 -> 00:00)
void setAlarmNextHour() {
  time_t now = time(nullptr);
  if (now < TIME_VALID_AFTER) {
    sayClip("no_time");                 // needs one NTP sync at least once
    return;
  }
  struct tm t;
  localtime_r(&now, &t);
  t.tm_min = 0;
  t.tm_sec = 0;
  t.tm_hour += 1;
  alarmAt = mktime(&t);
  alarmActive = true;
  printAlarm();
  sayClip("alarm_set");
}

void setAlarmAt(time_t when) {
  if (when <= time(nullptr)) return;
  alarmAt = when;
  alarmActive = true;
  printAlarm();
}

void cancelAlarm() {
  alarmActive = false;
  Serial.println("alarm cancelled");
  sayClip("alarm_off");
}

// rings until you press a button (or ALARM_RING_MAX_MS)
void ringAlarm() {
  alarmActive = false;
  Serial.println("ALARM");
  digitalWrite(LED, HIGH);
  uint32_t start = millis();

  while (millis() - start < ALARM_RING_MAX_MS) {
    if (buttonPressedNow()) break;
    playFile(clipPath("alarm_ring"));
    for (int i = 0; i < 6; i++) {        // beep-beep between the voice
      if (buttonPressedNow()) break;
      digitalWrite(BUZZER, HIGH);
      delay(120);
      digitalWrite(BUZZER, LOW);
      delay(180);
    }
  }

  digitalWrite(BUZZER, LOW);
  digitalWrite(LED, sessionOn ? HIGH : LOW);
  Serial.println("alarm stopped");
}

void checkAlarm() {
  if (!alarmActive) return;
  if (time(nullptr) < alarmAt) return;
  ringAlarm();
}

// ---------------------------------------------------------------- wifi
void ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!online) {
      online = true;
      noNetWarned = false;
      Serial.printf("online, ip=%s\n", WiFi.localIP().toString().c_str());
      startNtp();   // TZ set in setup()
    }
    return;
  }

  if (online) {
    online = false;
    Serial.println("wifi lost");
  }
  if (millis() - lastWifiTry < 15000) return;
  lastWifiTry = millis();

  Serial.println("wifi connecting...");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 8000) {
    delay(100);
  }
  online = (WiFi.status() == WL_CONNECTED);
  if (online) {
    noNetWarned = false;
    Serial.printf("online, ip=%s\n", WiFi.localIP().toString().c_str());
    startNtp();
  } else {
    Serial.println("offline mode");
  }
}

// ---------------------------------------------------------------- cloud turn
// Sends one WAV, plays the answer, and applies an alarm the backend asked for.
// One TLS session is kept alive between turns: on a classic ESP32 the handshake
// costs 300-700 ms, which is a large slice of the total answer time.
#if BACKEND_USE_TLS
WiFiClientSecure backendClient;
#endif

bool askCloudFile(const char *recPath) {
  if (!online) return false;

#if BACKEND_USE_TLS
  if (ESP.getFreeHeap() < TLS_MIN_HEAP) {
    Serial.printf("heap too low for TLS (%u) -> restart, session resumes\n",
                  (unsigned)ESP.getFreeHeap());
    delay(150);
    ESP.restart();
  }
#endif

  for (int attempt = 0; attempt < 2; attempt++) {
    HTTPClient http;
    http.setReuse(true);                 // keep the socket for the next question
#if BACKEND_USE_TLS
    http.setTimeout(45000);
    if (!http.begin(backendClient, BACKEND_URL)) {
      Serial.println("https begin failed");
      return false;
    }
#else
    http.setTimeout(30000);
    if (!http.begin(BACKEND_URL)) {
      Serial.println("http begin failed");
      return false;
    }
#endif
    http.addHeader("Content-Type", "audio/wav");
    http.addHeader("X-Device-Key", DEVICE_KEY);

    File rec = LittleFS.open(recPath, "r");
    if (!rec) {
      http.end();
      return false;
    }
    int code = http.sendRequest("POST", &rec, rec.size());
    rec.close();

    if (code != 200) {
      Serial.printf("backend returned %d (attempt %d)\n", code, attempt + 1);
      http.end();
      delay(200);
      continue;                          // server may have dropped the keep-alive
    }

    // the backend answers with headers, so there is no JSON to parse here
    String intent = http.header("X-Intent");
    String epochStr = http.header("X-Alarm-Epoch");
    if (intent == "set_alarm" && epochStr.length() > 0) {
      setAlarmAt((time_t)atol(epochStr.c_str()));
    } else if (intent == "cancel_alarm") {
      alarmActive = false;
      Serial.println("alarm cancelled by voice");
    }

    String transcript = http.header("X-Transcript");
    String replyText = http.header("X-Reply");
    if (transcript.length()) Serial.printf("you: %s\n", transcript.c_str());
    if (replyText.length()) Serial.printf("bot: %s\n", replyText.c_str());

    // MP3 when the backend has ffmpeg (8x smaller), WAV otherwise
    String ctype = http.header("Content-Type");
    bool isMp3 = ctype.indexOf("mpeg") >= 0;
    const char *replyPath = isMp3 ? "/reply.mp3" : "/reply.wav";

    File out = LittleFS.open(replyPath, "w");
    if (!out) {
      http.end();
      return false;
    }
    http.writeToStream(&out);
    out.close();
    http.end();

    // interrupted -> the session loop goes straight back to listening
    playFileInterruptible(replyPath);
    return true;
  }

  Serial.println("backend unreachable");
  return false;
}

// ---------------------------------------------------------------- prewarm
// One cheap GET /health right after the session starts: DNS resolved, TLS
// handshake done, the cloud instance awake. The socket is then reused.
void warmBackend() {
  if (!online) return;

  String u = BACKEND_URL;                 // ".../ask"
  int i = u.lastIndexOf('/');
  if (i > 0) u = u.substring(0, i);
  u += "/health";

  HTTPClient http;
  http.setReuse(true);
  http.setTimeout(8000);
#if BACKEND_USE_TLS
  if (ESP.getFreeHeap() < TLS_MIN_HEAP) return;
  if (!http.begin(backendClient, u)) return;
#else
  if (!http.begin(u)) return;
#endif
  http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.GET();
  Serial.printf("prewarm: %d\n", code);
  http.end();                             // reuse keeps the socket open
}

// ---------------------------------------------------------------- clips
// The offline Bangla clips (0-59, 1-12, name, alarm...) are fetched from the
// backend once and written to LittleFS. No Python, no filesystem upload.
#define CLIPS_MARKER "/clips/.ok"

String clipsUrl() {
  String u = BACKEND_URL;                 // ".../ask"
  int i = u.lastIndexOf('/');
  if (i > 0) u = u.substring(0, i);
  return u + "/clips.bin";
}

bool downloadClips() {
  if (LittleFS.exists(CLIPS_MARKER)) return true;
  if (!online) return false;

  Serial.println("downloading clips...");
  HTTPClient http;

#if BACKEND_USE_TLS
  if (ESP.getFreeHeap() < TLS_MIN_HEAP) {
    Serial.printf("heap too low for TLS (%u)\n", (unsigned)ESP.getFreeHeap());
    return false;
  }
  WiFiClientSecure tls;
#ifdef BACKEND_CA_CERT
  tls.setCACert(BACKEND_CA_CERT);
#else
  tls.setInsecure();
#endif
  http.setTimeout(120000);               // generating 72 clips takes a while
  if (!http.begin(tls, clipsUrl())) return false;
#else
  http.setTimeout(120000);
  if (!http.begin(clipsUrl())) return false;
#endif

  http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.GET();
  if (code != 200) {
    Serial.printf("clips: backend returned %d\n", code);
    http.end();
    return false;
  }

  uint8_t hdr[4];
  if (http.readBytes(hdr, 4) != 4 || hdr[0] != 'X' || hdr[1] != 'C' || hdr[2] != '1') {
    Serial.println("clips: bad bundle header");
    http.end();
    return false;
  }
  const char *ext = (hdr[3] == 1) ? ".mp3" : ".wav";
  Serial.printf("clips: bundle format %s\n", ext);

  int count = 0;
  while (true) {
    uint16_t nameLen = 0;
    if (http.readBytes((uint8_t *)&nameLen, 2) != 2 || nameLen == 0 || nameLen > 32) break;

    char name[33];
    if (http.readBytes((uint8_t *)name, nameLen) != nameLen) break;
    name[nameLen] = 0;

    uint32_t dataLen = 0;
    if (http.readBytes((uint8_t *)&dataLen, 4) != 4 || dataLen == 0) break;

    String path = String("/clips/") + name + ext;
    File f = LittleFS.open(path, "w");
    if (!f) {
      Serial.printf("clips: cannot write %s\n", path.c_str());
      break;
    }
    uint32_t left = dataLen;
    uint8_t buf[512];
    while (left > 0) {
      size_t want = (left < sizeof(buf)) ? left : sizeof(buf);
      size_t got = http.readBytes(buf, want);
      if (got == 0) break;
      f.write(buf, got);
      left -= got;
    }
    f.close();
    if (left > 0) break;                  // truncated download
    count++;
  }
  http.end();

  Serial.printf("clips: %d files written\n", count);
  if (count >= 60) {
    File m = LittleFS.open(CLIPS_MARKER, "w");
    if (m) {
      m.printf("%d\n", count);
      m.close();
    }
    return true;
  }
  return false;
}

// ---------------------------------------------------------------- session
// One button press starts this. It stays on until the board is powered off
// (SESSION_FOREVER 1): ask as many questions as you like, it answers and then
// goes back to listening by itself. Nothing to press between questions.
void runSession() {
  sessionOn = true;
  sessionWasOn = true;
  noNetWarned = false;
  digitalWrite(LED, HIGH);
  Serial.println("session ON (stays on until power off)");
#if PREWARM
  warmBackend();            // DNS + TLS + wake the cloud instance
#endif
  sayClip("listening");     // "bolo, shunchi" - recorded clip, no cloud needed
#if ANNOUNCE_TIME_ON_START
  // announce the time once, from the offline clips: nobody has to ask or press
  sayTime();
#endif

  unsigned long lastVoiceAt = millis();

  while (true) {
    checkAlarm();

    // long sessions fragment the 512 kB SRAM; restart before malloc starts failing
    if (ESP.getFreeHeap() < MIN_FREE_HEAP) {
      Serial.printf("low heap (%u bytes) -> restart, session will resume\n",
                    (unsigned)ESP.getFreeHeap());
      delay(150);
      ESP.restart();
    }

#if SESSION_IDLE_OFF_MS > 0
    if (millis() - lastVoiceAt > SESSION_IDLE_OFF_MS) {
      Serial.println("session idle timeout");
      break;
    }
#endif

    // WiFi may drop while the session runs for hours; keep trying quietly
    if (WiFi.status() != WL_CONNECTED) {
      ensureWifi();
    }

    // first boot: fetch the Bangla clips from the backend (once)
    if (online && !LittleFS.exists(CLIPS_MARKER)) {
      static unsigned long lastClipTry = 0;
      if (millis() - lastClipTry > 30000) {
        lastClipTry = millis();
        downloadClips();
      }
    }

    if (!online) {
      if (!noNetWarned) {
        sayClip("no_net");
        noNetWarned = true;
      }
#ifdef USE_KWS
      // offline fallback: 3 fixed Bangla keywords still work
      int intent = kwsListenOnce();
      if (intent == 1) sayTime();
      else if (intent == 2) setAlarmNextHour();
      else if (intent == 3) sayName();
      lastVoiceAt = millis();
#else
      delay(1000);
#endif
      continue;
    }

    int r = captureUtterance("/rec.wav");
    if (timeRequested) {                     // BOOT press while listening
      timeRequested = false;
      sayTime();
      lastVoiceAt = millis();
      continue;
    }
    if (r < 0) {                             // only if SESSION_FOREVER 0
      Serial.println("session stopped by button");
      break;
    }
    if (r == 0) continue;                    // nothing said, keep waiting

    lastVoiceAt = millis();
    if (!askCloudFile("/rec.wav")) {
      if (!noNetWarned) {
        sayClip("no_net");
        noNetWarned = true;
      }
      delay(300);
    }
    lastVoiceAt = millis();
    Serial.printf("ram: free=%u maxblock=%u\n",
                  (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMaxAllocHeap());
  }

  sessionOn = false;
  sessionWasOn = false;
  digitalWrite(LED, LOW);
  Serial.println("session OFF");
  sayClip("bye");
}

// ---------------------------------------------------------------- buttons
void handleMainButton() {
  static bool wasDown = false;
  static unsigned long downAt = 0;

  bool down = (digitalRead(BTN_MAIN) == LOW);
  if (down && !wasDown) {
    downAt = millis();
    wasDown = true;
    return;
  }
  if (down || !wasDown) return;

  wasDown = false;
  unsigned long held = millis() - downAt;
  if (held > LONG_PRESS_MS) {
    sayTime();                               // emergency: time without internet
  } else if (held > 50) {
    runSession();                            // one press = listening session
  }
}

void handleAlarmButton() {
  static bool wasDown = false;
  static unsigned long downAt = 0;

  bool down = (digitalRead(BTN_ALARM) == LOW);
  if (down && !wasDown) {
    downAt = millis();
    wasDown = true;
    return;
  }
  if (down || !wasDown) return;

  wasDown = false;
  unsigned long held = millis() - downAt;
  if (held > LONG_PRESS_MS) {
    cancelAlarm();
  } else if (held > 50) {
    setAlarmNextHour();
  }
}

// ---------------------------------------------------------------- setup / loop
void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(BTN_MAIN, INPUT_PULLUP);
  pinMode(BTN_ALARM, INPUT_PULLUP);
  pinMode(BUZZER, OUTPUT);
  pinMode(LED, OUTPUT);
  digitalWrite(BUZZER, LOW);
  digitalWrite(LED, LOW);

  setenv("TZ", "IST-5:30", 1);         // India; change for another timezone
  tzset();

  if (!LittleFS.begin(true)) {
    Serial.println("LittleFS mount failed - clips will not play");
  }

  audio.setPinout(SPK_BCLK, SPK_LRC, SPK_DIN);
  audio.setVolume(SPK_VOLUME);

  ensureWifi();
  if (online) downloadClips();

#if ALWAYS_ON
  Serial.println("ready - always listening, no button needed");
  runSession();          // never returns: listens until the board loses power
#else
  if (sessionWasOn) {
    // we restarted ourselves (low RAM); pick the session up again, no button
    Serial.println("ready - resuming session after restart");
    runSession();
  } else {
    Serial.println("ready - press the button to start listening");
  }
#endif
}

void loop() {
  audio.loop();
  ensureWifi();
  handleMainButton();
  handleAlarmButton();
  checkAlarm();
  delay(5);
}
