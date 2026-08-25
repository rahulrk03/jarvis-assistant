// Real microphone amplitude via the Web Audio API. The TTS path (speechSynthesis) exposes no
// audio stream a browser can analyse, so true amplitude is only obtainable for *input* — this drives
// the dictation waveform from the actual mic signal (RMS per animation frame), not a CSS fake.
//
// `startMicAnalyser(onLevel)` opens the mic, samples loudness as a 0..1 level each frame, and returns
// a stop() that tears everything down. It resolves to a no-op stopper if the mic is unavailable or
// permission is denied, so callers can fall back to the synthetic animation without special-casing.

type AudioCtor = typeof AudioContext;

function audioCtor(): AudioCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { AudioContext?: AudioCtor; webkitAudioContext?: AudioCtor };
  return w.AudioContext ?? w.webkitAudioContext ?? null;
}

export async function startMicAnalyser(onLevel: (level: number) => void): Promise<() => void> {
  const noop = () => {};
  const Ctor = audioCtor();
  if (!Ctor || !navigator?.mediaDevices?.getUserMedia) return noop;

  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    return noop; // permission denied / no device → caller falls back to synthetic bars
  }

  const ctx = new Ctor();
  const source = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  analyser.smoothingTimeConstant = 0.75; // gentle so the bars don't jitter
  source.connect(analyser);

  const buf = new Uint8Array(analyser.fftSize);
  let raf = 0;
  let stopped = false;

  const tick = () => {
    if (stopped) return;
    analyser.getByteTimeDomainData(buf);
    // RMS of the centered waveform → perceived loudness, normalized to a lively 0..1.
    let sum = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128;
      sum += v * v;
    }
    const rms = Math.sqrt(sum / buf.length);
    onLevel(Math.min(1, rms * 3.2));
    raf = requestAnimationFrame(tick);
  };
  raf = requestAnimationFrame(tick);

  return () => {
    if (stopped) return;
    stopped = true;
    cancelAnimationFrame(raf);
    try {
      source.disconnect();
    } catch {
      /* already gone */
    }
    stream.getTracks().forEach((t) => t.stop());
    void ctx.close().catch(() => {});
    onLevel(0);
  };
}
