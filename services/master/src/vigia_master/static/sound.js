// Alarmas sonoras generadas con Web Audio: no hay archivos de audio que cargar ni licenciar.
//
// Los patrones se inspiran en la norma de alarmas médicas IEC 60601-1-8: la prioridad
// alta es una ráfaga de 3 + 2 pulsos; la media, 3 pulsos; la técnica, un tono grave.
// La alarma de prioridad alta se repite más rápido y más fuerte cuando nadie la toma.

import { Alarm } from "./logic.js";

const PATTERNS = {
  [Alarm.HIGH]: { notes: [523, 698, 880, 0, 698, 880], every: 2500, gain: 0.5 },
  [Alarm.HIGH_ESCALATED]: { notes: [523, 698, 880, 0, 698, 880], every: 1200, gain: 0.9 },
  [Alarm.MEDIUM]: { notes: [523, 659, 784], every: 6000, gain: 0.4 },
  [Alarm.TECHNICAL]: { notes: [330], every: 15000, gain: 0.3 },
};
const PULSE = 0.13; // segundos de cada pulso
const GAP = 0.07;

export class AlarmSound {
  constructor() {
    this.context = null;
    this.level = Alarm.NONE;
    this.timer = null;
    this.onBlocked = () => {};
  }

  /** El navegador solo permite sonar tras una interacción, salvo en modo quiosco. */
  get blocked() {
    return !this.context || this.context.state !== "running";
  }

  async unlock() {
    this.context ??= new AudioContext();
    if (this.context.state !== "running") await this.context.resume();
    return !this.blocked;
  }

  setLevel(level) {
    if (level === this.level) return;
    this.level = level;
    clearInterval(this.timer);
    this.timer = null;
    const pattern = PATTERNS[level];
    if (!pattern) return;
    this.play(pattern);
    this.timer = setInterval(() => this.play(pattern), pattern.every);
  }

  /** Reproduce una vez el patrón de un nivel (botón «Probar sonido»). */
  test(level = Alarm.HIGH) {
    this.play(PATTERNS[level]);
  }

  play(pattern) {
    if (this.blocked) {
      this.onBlocked();
      return;
    }
    const ctx = this.context;
    let t = ctx.currentTime + 0.02;
    for (const frequency of pattern.notes) {
      if (frequency > 0) this.pulse(ctx, frequency, t, pattern.gain);
      t += PULSE + GAP + (frequency === 0 ? 0.15 : 0);
    }
  }

  pulse(ctx, frequency, start, gain) {
    // Tono con armónicos (más fácil de localizar y de oír en un pasillo que uno puro).
    const oscillator = ctx.createOscillator();
    const envelope = ctx.createGain();
    oscillator.type = "triangle";
    oscillator.frequency.value = frequency;
    envelope.gain.setValueAtTime(0, start);
    envelope.gain.linearRampToValueAtTime(gain, start + 0.015);
    envelope.gain.setValueAtTime(gain, start + PULSE - 0.03);
    envelope.gain.linearRampToValueAtTime(0, start + PULSE);
    oscillator.connect(envelope).connect(ctx.destination);
    oscillator.start(start);
    oscillator.stop(start + PULSE + 0.01);
  }
}
