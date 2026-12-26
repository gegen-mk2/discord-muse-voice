// IRIS Discord bridge v1 (Discord + home PC local pipeline).
//
// Behaviour:
//   - When TARGET_USER_ID joins VOICE_CHANNEL_ID, the bot auto-joins
//     (selfDeaf=false). Also joins at startup if the target is already in.
//   - 発話は確定後に captures/<tid>.wav へ保存する。
//   - queue/ の確定音声を名前順に再生し、再生完了後に削除する。
//   - 再生中も発話を受け取り、再生中の返答は止めない。
//   - When the target user leaves, the bot disconnects after a grace
//     period.
//
// Required env: DISCORD_TOKEN, GUILD_ID, VOICE_CHANNEL_ID, TARGET_USER_ID
// Optional env: TEST_WAV, SILENCE_MS (default 1000)

// Muse VM egress goes through an HTTP proxy. discord.js/@discordjs/voice
// open WebSockets via the `ws` package, which bypasses the proxy and dies
// with EPROTO. Route https.request (used for the WS upgrade) through the
// proxy agent when one is configured. (Harmless on the home PC, where no
// proxy env is set.)
import https from 'node:https';
if (process.env.https_proxy) {
  const { HttpsProxyAgent } = await import('https-proxy-agent');
  const agent = new HttpsProxyAgent(process.env.https_proxy);
  const origRequest = https.request;
  https.request = function (options, ...rest) {
    if (options && typeof options === 'object') {
      options = { ...options, agent };
      delete options.createConnection;
    }
    return origRequest.call(this, options, ...rest);
  };
}

import { Client, GatewayIntentBits } from 'discord.js';
import {
  joinVoiceChannel,
  createAudioPlayer,
  createAudioResource,
  EndBehaviorType,
  VoiceConnectionStatus,
  entersState,
} from '@discordjs/voice';
import prism from 'prism-media';
import {
  mkdirSync,
  readdirSync,
  readFileSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const {
  DISCORD_TOKEN,
  GUILD_ID,
  VOICE_CHANNEL_ID,
  TARGET_USER_ID,
  TEST_WAV,
  SILENCE_MS = '1000',
} = process.env;

for (const [name, value] of Object.entries({
  DISCORD_TOKEN,
  GUILD_ID,
  VOICE_CHANNEL_ID,
  TARGET_USER_ID,
})) {
  if (!value) {
    console.error(`missing env: ${name}`);
    process.exit(1);
  }
}

const here = dirname(fileURLToPath(import.meta.url));
const sessionDir = (process.env.SESSION_DIR || join(here, '..', 'iris-voice-alt', 'queue-discord')); // ALT: session flags live in the alt tree
const capturesDir = join(here, 'captures');
const queueDir = join(here, 'queue');
for (const d of [capturesDir, queueDir, join(sessionDir)]) {
  mkdirSync(d, { recursive: true });
}

const client = new Client({
  intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates],
});

let connection = null;
let player = null;
let recording = false;
let leaveTimer = null;
// B3/B5-fix (2026-12-24): reconnect + join-attempt generation.
// targetInChannel mirrors the target user's presence in the voice
// channel (kept from voiceStateUpdate / ready check). joinGen is
// bumped on every new attempt and on leave, so a stale attempt that
// finishes late can never destroy or overwrite a newer connection.
let targetInChannel = false;
let targetChannel = null;
let joinGen = 0;
let joinRetryTimer = null;
let joinRetryCount = 0;
const JOIN_RETRY_DELAYS_MS = [5_000, 10_000, 20_000, 30_000];
const JOIN_RETRY_MAX = 12;

function scheduleJoinRetry(reason) {
  if (!targetInChannel || !targetChannel) return;
  if (joinRetryCount >= JOIN_RETRY_MAX) {
    log(`join retry exhausted (${reason}); giving up until next join event`);
    return;
  }
  if (joinRetryTimer) return;
  const delay =
    JOIN_RETRY_DELAYS_MS[Math.min(joinRetryCount, JOIN_RETRY_DELAYS_MS.length - 1)];
  joinRetryCount += 1;
  log(`scheduling join retry #${joinRetryCount} in ${delay}ms (${reason})`);
  joinRetryTimer = setTimeout(() => {
    joinRetryTimer = null;
    if (targetInChannel && targetChannel && !connection) {
      joinChannel(targetChannel).catch((err) =>
        log('join retry failed', err.message),
      );
    }
  }, delay);
}

function cancelJoinRetry() {
  if (joinRetryTimer) {
    clearTimeout(joinRetryTimer);
    joinRetryTimer = null;
  }
}
let currentPlayingPath = null;

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

// --- turn id allocation -------------------------------------------------
// 発話識別子のカウンタと時刻を保存し、再起動後も重複させない。
const counterPath = join(here, 'turn-counter.json');
let counter = { n: 0, lastEpoch: 0 };
try {
  counter = { ...counter, ...JSON.parse(readFileSync(counterPath, 'utf8')) };
} catch {}
function nextTid() {
  counter.n += 1;
  const epoch = Math.max(Math.floor(Date.now() / 1000), counter.lastEpoch + 1);
  counter.lastEpoch = epoch;
  try {
    writeFileSync(counterPath, JSON.stringify(counter));
  } catch (err) {
    log('counter save failed', err.message);
  }
  return `turn-d${String(counter.n).padStart(3, '0')}-${epoch}`;
}

// 48kHz s16le mono -> 16kHz s16le mono (average of 3 samples).
function downsample48to16(buf) {
  const samples = Math.floor(buf.length / 2 / 3);
  const out = Buffer.alloc(samples * 2);
  for (let i = 0; i < samples; i++) {
    const a = buf.readInt16LE(i * 6);
    const b = buf.readInt16LE(i * 6 + 2);
    const c = buf.readInt16LE(i * 6 + 4);
    out.writeInt16LE(Math.round((a + b + c) / 3), i * 2);
  }
  return out;
}

function wavBuffer(pcm16, sampleRate = 16000) {
  const h = Buffer.alloc(44);
  h.write('RIFF', 0);
  h.writeUInt32LE(36 + pcm16.length, 4);
  h.write('WAVE', 8);
  h.write('fmt ', 12);
  h.writeUInt32LE(16, 16);
  h.writeUInt16LE(1, 20); // PCM
  h.writeUInt16LE(1, 22); // mono
  h.writeUInt32LE(sampleRate, 24);
  h.writeUInt32LE(sampleRate * 2, 28);
  h.writeUInt16LE(2, 32);
  h.writeUInt16LE(16, 34);
  h.write('data', 36);
  h.writeUInt32LE(pcm16.length, 40);
  return Buffer.concat([h, pcm16]);
}

function writeAtomic(path, data) {
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, data);
  renameSync(tmp, path);
}

// Playback-queue hygiene (2026-12-15): a late-generated reply sat in
// queue/ while the target was out and burst-played on rejoin
// (turn-d110 part2-4). On leave, drop every unplayed wav; on join,
// drop anything generated more than 60s ago before playback starts.
const QUEUE_STALE_MS = 60_000;
function clearQueue(reason, maxAgeMs = null) {
  let files;
  try {
    files = readdirSync(queueDir).filter((f) => f.endsWith('.wav'));
  } catch {
    return;
  }
  const now = Date.now();
  for (const f of files) {
    const path = join(queueDir, f);
    if (maxAgeMs !== null) {
      try {
        if (now - statSync(path).mtimeMs <= maxAgeMs) continue;
      } catch {
        continue;
      }
    }
    try {
      unlinkSync(path);
      log(`dropped queued file (${reason})`, f);
    } catch {}
  }
}

function subscribeToTarget(receiver) {
  receiver.speaking.on('start', (userId) => {
    if (userId !== TARGET_USER_ID || recording) return;
    recording = true;
    const tid = nextTid();
    const startedAt = Date.now();
    log('speaking start', tid);

    const opusStream = receiver.subscribe(userId, {
      end: { behavior: EndBehaviorType.AfterSilence, duration: Number(SILENCE_MS) },
    });
    const decoder = new prism.opus.Decoder({
      rate: 48000,
      channels: 1,
      frameSize: 960,
    });
    const chunks = [];
    opusStream.pipe(decoder);
    decoder.on('data', (chunk) => chunks.push(chunk));
    decoder.on('error', (err) => log('decoder error', err.message));
    opusStream.on('error', (err) => log('opus stream error', err.message));

    decoder.on('end', () => {
      recording = false;
      const pcm16 = downsample48to16(Buffer.concat(chunks));
      const seconds = pcm16.length / 2 / 16000;
      if (seconds < 0.2) {
        log(`discarded utterance ${seconds.toFixed(2)}s (too short) ${tid}`);
        return;
      }
      writeAtomic(join(capturesDir, `${tid}.wav`), wavBuffer(pcm16));
      writeAtomic(join(capturesDir, `${tid}.16k.raw`), pcm16);
      log(
        `utterance saved: ${tid} ${seconds.toFixed(2)}s ` +
          `(speech start ${new Date(startedAt).toISOString()})`,
      );
    });
  });
}

async function joinChannel(channel) {
  if (connection) return;
  const gen = ++joinGen;
  targetChannel = channel;
  log('joining voice channel', channel.id, `(attempt gen ${gen})`);
  const conn = joinVoiceChannel({
    channelId: channel.id,
    guildId: channel.guild.id,
    adapterCreator: channel.guild.voiceAdapterCreator,
    selfDeaf: false, // required: a deafened bot receives no audio
    selfMute: false,
  });
  connection = conn;
  conn.on('stateChange', (oldState, newState) => {
    log('connection state', oldState.status, '->', newState.status);
    // Established connection dropped: the library first tries its own
    // signalling recovery; if that fails, destroy and let the retry
    // scheduler rejoin while the target is still in the channel (B3).
    if (newState.status === VoiceConnectionStatus.Disconnected) {
      (async () => {
        // Recovery only counts when Ready is actually reached again;
        // passing through Signalling/Connecting is not recovery.
        try {
          await entersState(conn, VoiceConnectionStatus.Ready, 15_000);
          log('connection recovered to Ready');
        } catch {
          if (connection === conn) {
            log('connection recovery failed; destroying for rejoin');
            try { player?.stop(true); } catch {}
            try { conn.destroy(); } catch {}
            connection = null;
            player = null;
            currentPlayingPath = null;
            scheduleJoinRetry('disconnect recovery failed');
          }
        }
      })();
    }
  });
  conn.on('error', (err) => log('connection error', err.message));

  try {
    await entersState(conn, VoiceConnectionStatus.Ready, 20_000);
  } catch (err) {
    log('failed to reach Ready state:', err.message);
    // Code5: only tear down our own attempt. If a leave or a newer
    // attempt superseded us while we were waiting, leave the current
    // state (possibly a healthy new connection) untouched.
    if (connection === conn) {
      try { conn.destroy(); } catch {}
      connection = null;
      player = null;
    }
    if (gen === joinGen) scheduleJoinRetry('ready timeout');
    return;
  }
  if (gen !== joinGen || connection !== conn) {
    // Superseded while connecting (leave / newer attempt): do not
    // write join.flag or subscribe against stale state.
    log(`join attempt gen ${gen} superseded; dropping late Ready`);
    try { conn.destroy(); } catch {}
    return;
  }
  joinRetryCount = 0;
  cancelJoinRetry();
  log('voice connection ready');
  writeJoinFlags();

  subscribeToTarget(connection.receiver);

  clearQueue('stale on join', QUEUE_STALE_MS);
  player = createAudioPlayer();
  connection.subscribe(player);
  player.on('stateChange', (oldState, newState) => {
    log('player state', oldState.status, '->', newState.status);
  });
  player.on('error', (err) => log('player error', err.message));
  if (TEST_WAV) {
    log('playing TEST_WAV', TEST_WAV);
    player.play(createAudioResource(TEST_WAV));
  }
}

// 世代タグがある音声は、現在の入室世代との一致を検査する。
function currentJoinEpoch() {
  const qd = join(sessionDir);
  const read = (name) => {
    try {
      return Number(readFileSync(join(qd, name), 'utf8').trim()) || 0;
    } catch {
      return 0;
    }
  };
  const j = read('join.flag');
  const l = read('leave.flag');
  return j && j > l ? j : 0;
}

function sessionTagOf(fileName) {
  const m = fileName.match(/^\d+-\d+-s(\d+)-/);
  return m ? Number(m[1]) : null;
}

// Playback queue: drop .wav files into queue/ and they are played in name
// order whenever the player is idle and a connection exists. Played files
// are deleted. This is the loop-connection seam (TTS output -> Discord).
setInterval(() => {
  if (!connection || !player) return;
  if (player.state.status !== 'idle') return;
  // Playback finished (or was stopped): now it is safe to delete the
  // file. Deleting at play() time raced ffmpeg opening the path and
  // the resource ended after ~0.1s of silence (2026-12-15 live test).
  if (currentPlayingPath) {
    try { unlinkSync(currentPlayingPath); } catch {}
    currentPlayingPath = null;
  }
  let files;
  try {
    files = readdirSync(queueDir).filter((f) => f.endsWith('.wav')).sort();
  } catch {
    return;
  }
  if (files.length === 0) return;
  const tag = sessionTagOf(files[0]);
  if (tag !== null && tag !== currentJoinEpoch()) {
    log(`dropped queued file (session mismatch: tag=${tag} current=${currentJoinEpoch()})`, files[0]);
    try { unlinkSync(join(queueDir, files[0])); } catch {}
    return;
  }
  const path = join(queueDir, files[0]);
  log('playing queue file', files[0]);
  currentPlayingPath = path;
  player.play(createAudioResource(path));
}, 100); // PC parity: voice_app polls playback at 0.1s (was 500ms)

// 入室の印を更新し、前の退室の印を除去する。
function writeJoinFlags() {
  try {
    writeAtomic(
      join(sessionDir, 'join.flag'),
      String(Math.floor(Date.now() / 1000)),
    );
    try { unlinkSync(join(sessionDir, 'leave.flag')); } catch {}
  } catch (err) {
    log('join flag write failed', err.message);
  }
}

// 接続の有無によらず、退室の印を保存する。
function writeLeaveFlags() {
  try {
    writeAtomic(
      join(sessionDir, 'leave.flag'),
      String(Math.floor(Date.now() / 1000)),
    );
    unlinkSync(join(sessionDir, 'join.flag'));
  } catch {}
}

function leaveChannel(reason) {
  // Invalidate any in-flight join attempt and pending retry first, so
  // a late Ready from the old attempt cannot resurrect the session.
  joinGen += 1;
  cancelJoinRetry();
  joinRetryCount = 0;
  writeLeaveFlags();
  if (!connection) return;
  log('leaving voice channel:', reason);
  player?.stop(true);
  clearQueue('leave');
  connection.destroy();
  connection = null;
  player = null;
  currentPlayingPath = null;
}

client.on('voiceStateUpdate', async (oldState, newState) => {
  if (newState.id !== TARGET_USER_ID) return;
  const joinedTarget = newState.channelId === VOICE_CHANNEL_ID;
  const leftTarget =
    oldState.channelId === VOICE_CHANNEL_ID && newState.channelId !== VOICE_CHANNEL_ID;

  if (joinedTarget) {
    targetInChannel = true;
    targetChannel = newState.channel;
    // Rejoin inside the leave grace: connection still exists, so
    // joinChannel() would no-op; still sweep stale queue files.
    clearQueue('stale on rejoin', QUEUE_STALE_MS);
    if (leaveTimer) {
      clearTimeout(leaveTimer);
      leaveTimer = null;
      // Rejoin inside the grace: the connection survived, so
      // joinChannel() will no-op -- but the leave already ended the
      // previous session in the flags, so start a fresh session epoch
      // here or nothing downstream will treat this as a session.
      if (connection) writeJoinFlags();
    }
    await joinChannel(newState.channel);
  } else if (leftTarget) {
    targetInChannel = false;
    // End the session at the actual leave, not after the connection
    // grace: flags go out now so the loop/attendant stop and a quick
    // rejoin starts a new session epoch. The connection itself keeps
    // the 5s grace (a rejoin inside it reuses the connection, but
    // under the new join.flag epoch).
    joinGen += 1;
    cancelJoinRetry();
    writeLeaveFlags();
    leaveTimer = setTimeout(() => leaveChannel('target user left'), 5_000);
  }
});

client.once('ready', async () => {
  log(`logged in as ${client.user.tag}; waiting for target user to join channel ${VOICE_CHANNEL_ID}`);
  try {
    const guild = await client.guilds.fetch(GUILD_ID);
    const member = await guild.members.fetch(TARGET_USER_ID);
    if (member.voice.channelId === VOICE_CHANNEL_ID) {
      log('target already in channel; joining');
      targetInChannel = true;
      targetChannel = member.voice.channel;
      await joinChannel(member.voice.channel);
    }
  } catch (err) {
    log('ready check failed', err.message);
  }
});

for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, () => {
    leaveChannel(sig);
    client.destroy();
    process.exit(0);
  });
}

// ALT TEST HOOK (alt copy only): join/leave driven by control files,
// because the target user is not present in this test. Uses the same
// joinChannel/leaveChannel code paths as real voice state events.
// Disabled by default: set ALT_TEST_HOOK=1 to enable. Never enable in
// normal operation; the hook joins/leaves without a real user event.
import { existsSync, unlinkSync as unlinkSyncHook } from 'node:fs';
const controlDir = join(here, 'control');
if (process.env.ALT_TEST_HOOK === '1') setInterval(async () => {
  const joinCmd = join(controlDir, 'join.cmd');
  const leaveCmd = join(controlDir, 'leave.cmd');
  try {
    if (existsSync(leaveCmd)) {
      unlinkSyncHook(leaveCmd);
      targetInChannel = false;
      leaveChannel('alt test hook');
    }
    if (existsSync(joinCmd)) {
      unlinkSyncHook(joinCmd);
      const guild = await client.guilds.fetch(GUILD_ID);
      const channel = guild.channels.cache.get(VOICE_CHANNEL_ID) || await guild.channels.fetch(VOICE_CHANNEL_ID);
      targetInChannel = true;
      targetChannel = channel;
      await joinChannel(channel);
    }
  } catch (err) {
    log('alt test hook failed', err.message);
  }
}, 500);

await client.login(DISCORD_TOKEN);
