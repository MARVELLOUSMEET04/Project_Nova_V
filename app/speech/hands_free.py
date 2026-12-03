"""Background wake-word listener for hands-free local NOVA control."""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading
import time
from typing import Callable

from app.speech.voice_manager import (
    WAKE_GRAMMAR_JSON,
    VoiceManager,
    VoiceUnavailableError,
    ac_rms,
    apply_envelope_agc,
    downsample_pcm_16k,
    extract_wake_command,
    find_wake_in_stream,
    is_sleep_command,
    pcm_rms,
    play_chime,
)


class HandsFreeListener:
    """Continuously listen for 'Hey NOVA' / 'NOVA', manage awake follow-ups, and handle sleep/barge-in."""

    def __init__(
        self,
        voice: VoiceManager,
        on_command: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        wake_window_seconds: int = 3,
        pause_seconds: float = 0.25,
        on_sleep: Callable[[], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        awake_timeout_seconds: float = 14.0,
        on_mic_changed: Callable[[int | None, str], None] | None = None,
    ):
        self.voice = voice
        self.on_command = on_command
        self.on_error = on_error
        self.on_wake = on_wake
        self.on_barge_in = on_barge_in
        self.on_sleep = on_sleep
        self.on_partial = on_partial
        self.on_level = on_level
        self.on_mic_changed = on_mic_changed
        self.wake_window_seconds = max(1, min(int(wake_window_seconds), 8))
        self.pause_seconds = max(0.05, float(pause_seconds))
        self.awake_timeout_seconds = max(4.0, float(awake_timeout_seconds))
        self._stop_event = threading.Event()
        self._speaking_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._awake = False
        self._awake_until = 0.0
        self._sleep_cooldown_until = 0.0
        self._force_sleep_requested = False
        self._force_wake_requested = False
        self.live_level: int = 0
        self.last_heard: str = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_awake(self) -> bool:
        with self._state_lock:
            return self._awake

    def set_speaking(self, active: bool) -> None:
        """Pause wake transcription while NOVA is speaking to avoid speaker echo."""
        if active:
            self._speaking_event.set()
        else:
            self._speaking_event.clear()
            with self._state_lock:
                if self._awake:
                    self._awake_until = time.monotonic() + self.awake_timeout_seconds

    def notify_reply_finished(self) -> None:
        """Refresh the follow-up listening window once a spoken/thinking turn finishes."""
        with self._state_lock:
            if self._awake:
                self._awake_until = time.monotonic() + self.awake_timeout_seconds

    def wake_now(self) -> None:
        """Manually wake NOVA into active listening mode immediately."""
        with self._state_lock:
            self._sleep_cooldown_until = 0.0
            self._force_wake_requested = True
        self._enter_awake(play_audio_cue=True)

    def force_sleep(self) -> None:
        """Immediately return an active wake session back to quiet standby."""
        with self._state_lock:
            was_awake = self._awake
            self._awake = False
            self._awake_until = 0.0
            self._sleep_cooldown_until = time.monotonic() + 2.5
            self._force_sleep_requested = True
        if was_awake and self.on_sleep is not None:
            try:
                self.on_sleep()
            except Exception:
                pass

    def _enter_awake(self, play_audio_cue: bool = True) -> None:
        with self._state_lock:
            already = self._awake
            self._awake = True
            self._awake_until = time.monotonic() + self.awake_timeout_seconds
            self._sleep_cooldown_until = 0.0
            self._force_sleep_requested = False
        if not already and play_audio_cue:
            play_chime("wake")
        if not already and self.on_wake is not None:
            try:
                self.on_wake()
            except Exception:
                pass

    def _enter_sleep(self, play_audio_cue: bool = True) -> None:
        with self._state_lock:
            was_awake = self._awake
            self._awake = False
            self._awake_until = 0.0
            self._sleep_cooldown_until = time.monotonic() + 2.5
            self._force_sleep_requested = True
        if was_awake:
            if play_audio_cue:
                play_chime("sleep")
            if self.on_sleep is not None:
                try:
                    self.on_sleep()
                except Exception:
                    pass

    def start(self) -> None:
        """Validate local speech availability and start the background listener."""
        if self.is_running:
            return
        if self.voice.engine == "vosk" and not self.voice.model_path.is_dir():
            raise VoiceUnavailableError(
                f"The local Vosk model is missing at {self.voice.model_path}."
            )
        if self.voice.engine not in {"vosk", "whisper"}:
            raise VoiceUnavailableError("NOVA_STT_ENGINE must be 'whisper' or 'vosk'.")
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="nova-hands-free",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the background wake-word loop."""
        self._stop_event.set()
        self._enter_sleep(play_audio_cue=False)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def process_once(self) -> str | None:
        """Run one wake-word listen cycle; returns dispatched command text or None."""
        if self._speaking_event.is_set():
            return None
        try:
            transcript = self.voice.listen_vad(
                max_seconds=self.wake_window_seconds,
                silence_seconds=0.9,
            )
        except VoiceUnavailableError as error:
            if "didn't hear clear speech" in str(error).lower():
                return None
            raise

        command = extract_wake_command(transcript)
        if command is None:
            return None
        if is_sleep_command(command):
            self._enter_sleep(play_audio_cue=True)
            return None
        if command == "":
            self._enter_awake(play_audio_cue=True)
            try:
                command = self.voice.listen_vad(
                    max_seconds=self.voice.duration,
                    silence_seconds=1.2,
                )
            except VoiceUnavailableError as error:
                if "didn't hear clear speech" in str(error).lower():
                    return None
                raise
            if is_sleep_command(command):
                self._enter_sleep(play_audio_cue=True)
                return None

        if command.strip():
            self.on_command(command.strip())
            return command.strip()
        return None

    def _monitor_barge_in(self) -> bool:
        """Interrupt active speech if sustained user speech is detected during playback."""
        detector = getattr(self.voice, "detect_speech_burst", None)
        if not callable(detector):
            return False
        if not detector(stop_event=self._stop_event):
            return False
        stopper = getattr(self.voice, "stop_speaking", None)
        if callable(stopper):
            stopper()
        self.set_speaking(False)
        if self.on_barge_in is not None:
            try:
                self.on_barge_in()
            except Exception:
                pass
        return True

    def _dispatch_recognized_text(self, text: str, was_wake_utt: bool) -> None:
        cleaned = " ".join(re.sub(r"\[unk\]", " ", str(text or ""), flags=re.IGNORECASE).split()).strip()
        if not cleaned:
            return
        self.last_heard = cleaned[:100]

        wake_sub = find_wake_in_stream(cleaned, allow_bare_nova=False)
        if is_sleep_command(cleaned) or (wake_sub is not None and is_sleep_command(wake_sub)):
            self._enter_sleep(play_audio_cue=True)
            return

        if was_wake_utt or not self.is_awake:
            cmd = wake_sub if wake_sub is not None else extract_wake_command(cleaned, include_aliases=True)
            if cmd is None:
                return
            self._enter_awake(play_audio_cue=True)
            if cmd and not is_sleep_command(cmd):
                self.on_command(cmd)
            elif cmd and is_sleep_command(cmd):
                self._enter_sleep(play_audio_cue=True)
            return

        follow_up = (wake_sub if wake_sub is not None else cleaned).strip(" .?!,")
        if is_sleep_command(follow_up):
            self._enter_sleep(play_audio_cue=True)
            return
        if len(follow_up) >= 2:
            with self._state_lock:
                self._awake_until = time.monotonic() + self.awake_timeout_seconds
            self.on_command(follow_up)

    def _run_streaming_vosk_loop(self) -> None:
        """Continuous dual-recognizer Vosk stream: constrained wake spotter + full command decoder."""
        import sounddevice as audio

        model, kaldi_cls, vosk_ffi = self.voice.ensure_vosk_model()
        whisper_ready = isinstance(self.voice, VoiceManager) and self.voice.has_whisper()
        if whisper_ready:
            threading.Thread(
                target=self.voice.preload_whisper,
                daemon=True,
                name="nova-whisper-preload",
            ).start()
        cmd_rec = kaldi_cls(model, self.voice.sample_rate)
        try:
            wake_rec = kaldi_cls(model, self.voice.sample_rate, WAKE_GRAMMAR_JSON)
        except TypeError:
            wake_rec = cmd_rec

        decode_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-asr-decode")
        wake_in_utt = False
        wake_detected_at = 0.0
        last_speech_at = time.monotonic()
        last_partial_change_at = time.monotonic()
        last_cmd_partial = ""
        last_partial_sent = ""
        last_reset_at = time.monotonic()
        utt_has_speech = False
        speech_frames = 0
        was_speaking = False
        barge_hits = 0
        failed_devices: set[int] = set()
        failovers = 0
        pre_roll: deque[bytes] = deque(maxlen=15)
        utt_chunks: list[bytes] = []

        def _complete_utterance_pcm(captured_pcm: bytes, vosk_text: str, was_wake: bool) -> None:
            if self._stop_event.is_set():
                return
            vosk_clean = " ".join(re.sub(r"\[unk\]", " ", str(vosk_text or ""), flags=re.IGNORECASE).split()).strip(" .?!,")
            if vosk_clean and is_sleep_command(vosk_clean):
                self._enter_sleep(play_audio_cue=True)
                return
            if whisper_ready and len(captured_pcm) >= 4800:
                try:
                    w_spoken = self.voice.transcribe_command_whisper(captured_pcm)
                except Exception:
                    w_spoken = ""
                cleaned_w = " ".join(str(w_spoken or "").strip().split()).strip(" .?!,")
                if cleaned_w:
                    if is_sleep_command(cleaned_w):
                        self._enter_sleep(play_audio_cue=True)
                        return
                    if was_wake:
                        sub = find_wake_in_stream(cleaned_w, allow_bare_nova=False)
                        if sub is None:
                            sub = extract_wake_command(cleaned_w, include_aliases=True)
                        if sub is not None:
                            sub_clean = sub.strip(" .?!,")
                            if is_sleep_command(sub_clean):
                                self._enter_sleep(play_audio_cue=True)
                                return
                            if sub_clean:
                                self.last_heard = sub_clean[:100]
                                with self._state_lock:
                                    self._awake_until = time.monotonic() + self.awake_timeout_seconds
                                self.on_command(sub_clean)
                            return
                        wake_fillers = {"hey", "nova", "noah", "ok", "okay", "hi", "hello", "um", "uh", "you"}
                        if len(cleaned_w) >= 2 and cleaned_w.lower() not in wake_fillers:
                            self.last_heard = cleaned_w[:100]
                            with self._state_lock:
                                self._awake_until = time.monotonic() + self.awake_timeout_seconds
                            self.on_command(cleaned_w)
                        return
                    self._dispatch_recognized_text(cleaned_w, False)
                    return
            if vosk_clean:
                self._dispatch_recognized_text(vosk_clean, was_wake)

        def _flush_utterance(vosk_text: str, was_wake_flag: bool, now_ts: float) -> None:
            nonlocal wake_in_utt, utt_has_speech, speech_frames, last_cmd_partial, last_partial_sent, last_reset_at
            captured_pcm = b"".join(utt_chunks)
            utt_chunks.clear()
            wake_in_utt = False
            utt_has_speech = False
            speech_frames = 0
            last_cmd_partial = ""
            last_partial_sent = ""
            last_reset_at = now_ts
            cmd_rec.Reset()
            if wake_rec is not cmd_rec:
                wake_rec.Reset()
            if vosk_text or ((was_wake_flag or self.is_awake) and len(captured_pcm) >= 4800):
                decode_executor.submit(_complete_utterance_pcm, captured_pcm, vosk_text, was_wake_flag)

        try:
            while not self._stop_event.is_set():
                target_dev, capture_rate, capture_ch = self.voice.resolve_stream_config(self.voice.input_device)
                threshold = self.voice.calibrate_noise_floor()
                noise_floor = max(45.0, threshold / 1.65)
                block_frames = max(256, capture_rate // 10)  # 100ms chunks
                rate_state = None
                agc_gain = 1.0
                reopen_reason = ""

                try:
                    with audio.RawInputStream(
                        samplerate=capture_rate,
                        blocksize=block_frames,
                        channels=capture_ch,
                        dtype="int16",
                        device=target_dev,
                    ) as stream:
                        while not self._stop_event.is_set():
                            try:
                                raw_bytes, _overflowed = stream.read(block_frames)
                            except Exception as err:
                                reopen_reason = f"Microphone stream error: {err}"
                                break

                            block, rate_state = downsample_pcm_16k(
                                bytes(raw_bytes),
                                capture_rate,
                                channels=capture_ch,
                                state=rate_state,
                            )
                            if not block:
                                continue

                            now = time.monotonic()
                            rms = ac_rms(block)
                            self.live_level = int(
                                max(0.0, min((rms / max(threshold * 2.2, 480.0)) * 100.0, 100.0))
                            )

                            with self._state_lock:
                                if self._force_sleep_requested or self._force_wake_requested:
                                    self._force_sleep_requested = False
                                    self._force_wake_requested = False
                                    wake_in_utt = False
                                    utt_has_speech = False
                                    speech_frames = 0
                                    last_cmd_partial = ""
                                    last_partial_sent = ""
                                    last_partial_change_at = now
                                    utt_chunks.clear()
                                    pre_roll.clear()
                                    cmd_rec.Reset()
                                    if wake_rec is not cmd_rec:
                                        wake_rec.Reset()

                            if self._speaking_event.is_set():
                                if not was_speaking:
                                    was_speaking = True
                                    wake_in_utt = False
                                    utt_has_speech = False
                                    speech_frames = 0
                                    last_cmd_partial = ""
                                    last_partial_sent = ""
                                    utt_chunks.clear()
                                    pre_roll.clear()
                                    cmd_rec.Reset()
                                    if wake_rec is not cmd_rec:
                                        wake_rec.Reset()
                                barge_threshold = max(1400.0, threshold * 2.4)
                                if rms >= barge_threshold:
                                    barge_hits += 1
                                    if barge_hits >= 2:
                                        barge_hits = 0
                                        was_speaking = False
                                        self.voice.stop_speaking()
                                        self.set_speaking(False)
                                        self._enter_awake(play_audio_cue=False)
                                        if self.on_barge_in is not None:
                                            try:
                                                self.on_barge_in()
                                            except Exception:
                                                pass
                                else:
                                    barge_hits = 0
                                continue
                            if was_speaking:
                                was_speaking = False
                                last_speech_at = now
                                last_partial_change_at = now

                            barge_hits = 0
                            if not utt_has_speech and not wake_in_utt and not last_cmd_partial and rms < threshold * 1.15:
                                noise_floor = noise_floor * 0.96 + rms * 0.04
                                threshold = max(110.0, min(noise_floor * 1.65, 1800.0))

                            if self.on_level is not None and (self.is_awake or wake_in_utt):
                                span = max(threshold * 1.8, 520.0)
                                norm_level = max(0.0, min((rms - threshold * 0.45) / span, 1.0))
                                try:
                                    self.on_level(norm_level)
                                except Exception:
                                    pass

                            with self._state_lock:
                                timed_out = (
                                    self._awake
                                    and not wake_in_utt
                                    and not utt_has_speech
                                    and self._awake_until > 0
                                    and now >= self._awake_until
                                )
                            if timed_out:
                                wake_in_utt = False
                                utt_has_speech = False
                                speech_frames = 0
                                last_cmd_partial = ""
                                last_partial_sent = ""
                                utt_chunks.clear()
                                pre_roll.clear()
                                cmd_rec.Reset()
                                if wake_rec is not cmd_rec:
                                    wake_rec.Reset()
                                self._enter_sleep(play_audio_cue=True)
                                continue

                            if rms >= threshold:
                                last_speech_at = now
                                speech_frames += 1
                                if speech_frames >= 2 or wake_in_utt:
                                    utt_has_speech = True
                                with self._state_lock:
                                    if self._awake:
                                        self._awake_until = now + self.awake_timeout_seconds

                            pre_roll.append(block)
                            if wake_in_utt or utt_chunks or (self.is_awake and rms >= threshold):
                                if not utt_chunks and len(pre_roll) > 1:
                                    utt_chunks.extend(list(pre_roll)[-6:])
                                elif len(utt_chunks) < 140:
                                    utt_chunks.append(block)

                            if (
                                utt_chunks
                                and not utt_has_speech
                                and not wake_in_utt
                                and not last_cmd_partial
                                and (now - last_speech_at) >= 0.55
                            ):
                                utt_chunks.clear()
                                speech_frames = 0

                            decoded_block, agc_gain = apply_envelope_agc(
                                block,
                                current_gain=agc_gain,
                                min_active_rms=max(40.0, min(threshold * 0.6, 180.0)),
                            )
                            pcm_ptr = vosk_ffi.from_buffer("char[]", decoded_block)

                            with self._state_lock:
                                in_sleep_cooldown = (not self._awake) and (now < self._sleep_cooldown_until)
                            if in_sleep_cooldown:
                                continue

                            cmd_acc = cmd_rec.AcceptWaveform(pcm_ptr)
                            wake_acc = (
                                wake_rec.AcceptWaveform(pcm_ptr)
                                if (wake_rec is not cmd_rec and not self.is_awake)
                                else False
                            )

                            if not self.is_awake and not wake_in_utt and wake_rec is not cmd_rec:
                                w_txt = (
                                    str(json.loads(wake_rec.Result()).get("text", ""))
                                    if wake_acc
                                    else str(json.loads(wake_rec.PartialResult()).get("partial", ""))
                                )
                                if is_sleep_command(w_txt):
                                    wake_in_utt = False
                                    last_cmd_partial = ""
                                    last_partial_sent = ""
                                    wake_rec.Reset()
                                    cmd_rec.Reset()
                                elif find_wake_in_stream(w_txt, allow_bare_nova=False) is not None:
                                    wake_in_utt = True
                                    utt_has_speech = True
                                    wake_detected_at = now
                                    last_partial_change_at = now
                                    utt_chunks = list(pre_roll)
                                    self.last_heard = "Hey NOVA"
                                    self._enter_awake(play_audio_cue=True)
                                    wake_rec.Reset()
                                    if last_cmd_partial and find_wake_in_stream(last_cmd_partial, allow_bare_nova=False) is None and len(last_cmd_partial.split()) <= 3:
                                        last_cmd_partial = ""
                                        last_partial_sent = ""
                                        cmd_rec.Reset()
                                elif wake_acc or (now - last_reset_at) >= 4.0:
                                    last_reset_at = now
                                    if not last_cmd_partial:
                                        wake_rec.Reset()
                                        cmd_rec.Reset()

                            if cmd_acc:
                                final_text = str(json.loads(cmd_rec.Result()).get("text", "")).strip()
                                _flush_utterance(final_text, wake_in_utt, now)
                                continue

                            partial = str(json.loads(cmd_rec.PartialResult()).get("partial", "")).strip()
                            if partial != last_cmd_partial:
                                last_cmd_partial = partial
                                last_partial_change_at = now
                            if partial:
                                if is_sleep_command(partial) and (self.is_awake or wake_in_utt):
                                    wake_in_utt = False
                                    utt_has_speech = False
                                    speech_frames = 0
                                    last_cmd_partial = ""
                                    last_partial_sent = ""
                                    last_reset_at = now
                                    utt_chunks.clear()
                                    cmd_rec.Reset()
                                    if wake_rec is not cmd_rec:
                                        wake_rec.Reset()
                                    self._enter_sleep(play_audio_cue=True)
                                    continue
                                if not self.is_awake and not wake_in_utt:
                                    if find_wake_in_stream(partial, allow_bare_nova=False) is not None:
                                        wake_in_utt = True
                                        utt_has_speech = True
                                        wake_detected_at = now
                                        utt_chunks = list(pre_roll)
                                        self._enter_awake(play_audio_cue=True)
                                if (self.is_awake or wake_in_utt) and not utt_chunks:
                                    utt_chunks.extend(list(pre_roll)[-6:])
                                if self.is_awake:
                                    utt_has_speech = True
                                if (self.is_awake or wake_in_utt) and self.on_partial is not None:
                                    shown = extract_wake_command(partial, include_aliases=True)
                                    clean_partial = shown if shown is not None else partial
                                    if clean_partial and clean_partial != last_partial_sent:
                                        last_partial_sent = clean_partial
                                        self.last_heard = clean_partial[:100]
                                        try:
                                            self.on_partial(clean_partial)
                                        except Exception:
                                            pass

                            if len(utt_chunks) >= 5 and (wake_in_utt or utt_has_speech or bool(partial)):
                                silence_elapsed = now - last_speech_at
                                partial_idle = now - last_partial_change_at
                                since_wake = (now - wake_detected_at) if wake_in_utt else 2.0
                                ready_to_flush = (
                                    (silence_elapsed >= 0.80 and (not partial or partial_idle >= 0.70))
                                    or (bool(partial) and partial_idle >= 1.55)
                                    or len(utt_chunks) >= 135
                                )
                                if since_wake >= 0.85 and ready_to_flush:
                                    final_text = str(json.loads(cmd_rec.FinalResult()).get("text", "")).strip() or partial
                                    _flush_utterance(final_text, wake_in_utt, now)
                except Exception as err:
                    reopen_reason = f"Microphone stream error: {err}"

                if self._stop_event.is_set() or not reopen_reason:
                    break
                if isinstance(target_dev, int):
                    failed_devices.add(target_dev)
                failovers += 1
                if failovers > 3:
                    raise VoiceUnavailableError(reopen_reason)
                new_id, new_name = self.voice.pick_best_working_device(
                    preferred_id=None,
                    exclude_ids=failed_devices,
                )
                if new_id is None or new_id in failed_devices:
                    raise VoiceUnavailableError(reopen_reason)
                cmd_rec.Reset()
                if wake_rec is not cmd_rec:
                    wake_rec.Reset()
                if self.on_mic_changed is not None:
                    try:
                        self.on_mic_changed(new_id, new_name)
                    except Exception:
                        pass
                time.sleep(0.15)
        finally:
            decode_executor.shutdown(wait=False)

    def _loop(self) -> None:
        if isinstance(self.voice, VoiceManager) and self.voice.engine == "vosk":
            try:
                self._run_streaming_vosk_loop()
                return
            except VoiceUnavailableError as error:
                if self.on_error is not None:
                    self.on_error(str(error))
                self._stop_event.set()
                return
            except Exception as error:
                if self.on_error is not None:
                    self.on_error(f"Hands-free listener stopped: {error}")
                self._stop_event.set()
                return

        while not self._stop_event.is_set():
            if self._speaking_event.is_set():
                if self.on_barge_in is not None and self._monitor_barge_in():
                    continue
                if self._stop_event.wait(self.pause_seconds):
                    break
                continue
            try:
                self.process_once()
            except VoiceUnavailableError as error:
                if self.on_error is not None:
                    self.on_error(str(error))
                self._stop_event.set()
                break
            except Exception as error:
                if self.on_error is not None:
                    self.on_error(f"Hands-free listener stopped: {error}")
                self._stop_event.set()
                break
            if self._stop_event.wait(self.pause_seconds):
                break
