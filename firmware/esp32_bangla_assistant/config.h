// config.h - edit everything here, nothing else needs touching
#pragma once

// ---------- WiFi ----------
#define WIFI_SSID      "your-wifi-name"
#define WIFI_PASS      "your-wifi-password"

// ---------- backend (the Python service in backend/main.py) ----------
// Public URL of the deployed backend. No laptop on your network needed.
//   cloud (recommended) : "https://your-app.onrender.com/ask"
//   own LAN, no TLS     : "http://192.168.1.50:8000/ask"   (BACKEND_USE_TLS 0)
#define BACKEND_URL     "https://your-app.onrender.com/ask"
#define BACKEND_USE_TLS 1
// Shared secret: must match the DEVICE_KEY env var on the server. Stops
// strangers from using your Sarvam credits on a public URL.
#define DEVICE_KEY      "change-me-to-a-long-random-string"
// Optional but better than setInsecure(): the host's root CA, e.g. ISRG Root X1
// #define BACKEND_CA_CERT "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----\n"
#define TLS_MIN_HEAP    55000        // TLS handshake needs ~40 kB free heap

// ---------- I2S microphone (INMP441) ----------
#define MIC_BCK        26
#define MIC_WS         25
#define MIC_SD         34    // input-only pin, perfect for mic data
#define MIC_GAIN       2     // raise to 4 if recordings are too quiet

// ---------- I2S speaker (MAX98357A) ----------
#define SPK_BCLK       27
#define SPK_LRC        33
#define SPK_DIN        22
#define SPK_VOLUME     14    // 0..21

// ---------- buttons / output ----------
#define BTN_MAIN       4     // short = listening session on/off, long = say the time
#define BTN_ALARM      0     // onboard BOOT button: short = alarm at next full hour, long = cancel
#define BUZZER         23    // optional piezo buzzer, + to this pin, - to GND
#define LED            2     // on while the session is listening

// ---------- behaviour ----------
#define ASSISTANT_NAME "Json"        // spoken by the LLM; offline clip says "আমার নাম জেসন"
#define REC_RATE       16000         // mic sample rate, must match backend expectation

// listening session
// One button press starts the session and it stays on until the board is powered
// off (or, if you set SESSION_FOREVER 0, until the button is pressed again).
// ALWAYS_ON 1 = board on holei shunte shuru; 0 = ekbar button chaple session chalu
#define ALWAYS_ON 0
// 0 = session shuru te chup thake; somoy bole shudhu jokhon jiggesh korbe
// (1 korle session shuru holei ekbar somoy bole dito)
#define ANNOUNCE_TIME_ON_START 0
#define SESSION_FOREVER 1            // 1 = never stops by itself, 0 = button toggles
#define SESSION_IDLE_OFF_MS 0        // 0 = never auto-off; e.g. 600000 = 10 min of total silence
#define WAKE_TIMEOUT_MS 3000         // no speech for this long -> loop again (lets alarm/wifi be checked)
#define SILENCE_MS      350          // this much quiet after speech = you finished talking (lower = snappier)
// Warm the DNS + TLS session before you speak, so the first question of a
// session does not pay for them (~0.3-0.8 s).
#define PREWARM         1
#define MAX_UTTER_MS    8000         // hard stop for one question
#define VAD_THRESHOLD   350          // RMS voice threshold; raise it in a noisy room
// RAM guard: the session runs for hours, so if the heap ever gets this low the
// board restarts itself and resumes the session automatically (see runSession).
#define MIN_FREE_HEAP   25000
#define LONG_PRESS_MS   1200

// alarm
#define ALARM_RING_MAX_MS 60000      // keeps ringing until a button is pressed, max this long

// ---------- barge-in ----------
// Talking while the answer is playing stops it (then it listens to you again).
// Classic ESP32 has no echo cancellation, so this is energy based: it compares
// your voice against the speaker echo level. Speak close to the mic; if the
// device stops itself mid-answer, raise BARGE_IN_FACTOR or lower the volume.
#define BARGE_IN         1
#define BARGE_IN_FACTOR  2.5f        // how much louder than the echo baseline = you
#define BARGE_IN_MIN_RMS 900         // absolute floor so a quiet room never triggers
#define BARGE_IN_MS      250         // sustained this long before playback stops
// while the answer plays, the mic is kept in a small buffer so the first word of
// your interruption is not lost when it stops
#define PREROLL_MS       400

// ---------- optional offline keyword spotting ----------
// Train a small model (Edge Impulse) for 3 Bangla keywords, then drop kws.h in
// this folder and uncomment the next line. Works in offline sessions.
// #define USE_KWS
