import os
import sys
import shutil
import tempfile
import subprocess
import multiprocessing as mp
from pathlib import Path
from datetime import timedelta
import time
import threading

import ttkbootstrap as tb
from ttkbootstrap.constants import *
import tkinter as tk
from tkinter import filedialog, messagebox


# =========================================================
# CONFIG VISUAL (ajuste as cores se quiser)
# =========================================================
# Se quiser deixar com as cores oficiais do Círculo Saúde, me manda os HEX que eu configuro “na régua”.
APP_THEME = "flatly"  # bons: flatly, cosmo, litera, darkly


# =========================================================
# Utilitários
# =========================================================
def format_timestamp(seconds):
    td = timedelta(seconds=float(seconds))
    return str(td).split(".")[0]


def fmt_hhmmss(seconds):
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def app_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return None


def find_ffmpeg():
    # 1) PATH
    ff = shutil.which("ffmpeg")
    if ff:
        return ff

    base = app_base_dir()

    # 2) Bundle (caso um dia use onefile)
    bdir = bundled_dir()
    if bdir:
        c = bdir / "ffmpeg" / "ffmpeg.exe"
        if c.exists():
            return str(c)

    # 3) Ao lado do app
    c = base / "ffmpeg" / "ffmpeg.exe"
    if c.exists():
        return str(c)

    # 4) Um nível acima
    c = (base / ".." / "ffmpeg" / "ffmpeg.exe").resolve()
    if c.exists():
        return str(c)

    raise FileNotFoundError(
        "Nao encontrei o ffmpeg.exe.\n"
        "Garanta que existe: ffmpeg\\ffmpeg.exe na mesma pasta do app."
    )


def choose_video():
    return filedialog.askopenfilename(
        title="Selecione um video",
        filetypes=[
            ("Videos", "*.mp4 *.mkv *.mov *.avi *.wmv *.m4v"),
            ("Todos os arquivos", "*.*"),
        ],
    )


def choose_text_file():
    return filedialog.askopenfilename(
        title="Selecione um arquivo de texto (.md/.txt)",
        filetypes=[
            ("Markdown/Text", "*.md *.txt"),
            ("Todos os arquivos", "*.*"),
        ],
    )


def get_audio_duration_seconds(audio_path):
    # Duração via whisper.load_audio (precisa ffmpeg acessível pelo PATH)
    import whisper

    audio = whisper.load_audio(audio_path)  # numpy float32
    return float(len(audio) / 16000.0)


# =========================================================
# Worker (processo separado) + Progresso estimado
# =========================================================
def worker_transcribe(queue, video_path, ffmpeg_bin, model_name, language, keep_audio):
    def log(msg):
        queue.put(("log", str(msg)))

    def stage(name):
        queue.put(("stage", str(name)))

    def progress(pct, eta_seconds, elapsed_seconds):
        queue.put(("progress", float(pct), float(eta_seconds), float(elapsed_seconds)))

    def done(ok, payload):
        queue.put(("done", bool(ok), str(payload)))

    try:
        # FIX CRÍTICO: em .exe --windowed, sys.stdout/sys.stderr podem ser None
        if getattr(sys, "frozen", False):
            if sys.stdout is None:
                sys.stdout = open(os.devnull, "w", encoding="utf-8")
            if sys.stderr is None:
                sys.stderr = open(os.devnull, "w", encoding="utf-8")

        # FIX DEFINITIVO DO WinError 2:
        # Whisper chama "ffmpeg" pelo NOME (PATH), então colocamos a pasta do ffmpeg no PATH.
        ffmpeg_dir = str(Path(ffmpeg_bin).resolve().parent)
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

        # reduzir escrita de barras internas
        os.environ.setdefault("TQDM_DISABLE", "1")

        video_p = Path(video_path)
        md_out = video_p.with_suffix(".md")

        tmp_dir = Path(tempfile.gettempdir())
        audio_temp = tmp_dir / "audio_otimizado_16k_mono.mp3"
        audio_clip = tmp_dir / "clip_calibracao_60s.mp3"

        log("Video: " + str(video_path))
        log("FFmpeg: " + str(ffmpeg_bin))
        log("FFmpeg dir no PATH: " + str(ffmpeg_dir))
        log("Audio temp: " + str(audio_temp))
        log("Saida MD: " + str(md_out))
        log("")

        # 1) FFmpeg (sem telas pretas)
        stage("ffmpeg")
        log("Extraindo audio e removendo silencios longos...")

        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            video_path,
            "-af",
            "silenceremove=1:0:-50dB",
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-ab",
            "32k",
            "-y",
            str(audio_temp),
        ]

        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NO_WINDOW

        res = subprocess.run(
            cmd, capture_output=True, text=True, creationflags=creationflags
        )
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            raise RuntimeError("FFmpeg falhou.\n\nErro:\n" + err)

        log("Audio extraido com sucesso.\n")

        # 2) Modelo
        stage("model")
        log("Carregando Whisper '" + str(model_name) + "' ...")
        import whisper

        model = whisper.load_model(model_name)
        log("Modelo carregado.\n")

        # 3) Estimativa (calibracao 60s - mais preciso)
        stage("transcribe")
        log("Calculando estimativa de tempo (calibrando 60s)...")

        try:
            total_sec = get_audio_duration_seconds(str(audio_temp))
            total_sec = max(1.0, total_sec)

            # preferência: mais preciso mesmo com +1 minuto extra
            clip_len = 60.0 if total_sec >= 60.0 else max(10.0, total_sec * 0.5)

            cmd_clip = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                "0",
                "-t",
                str(int(clip_len)),
                "-i",
                str(audio_temp),
                "-y",
                str(audio_clip),
            ]

            res_clip = subprocess.run(
                cmd_clip, capture_output=True, text=True, creationflags=creationflags
            )
            if res_clip.returncode != 0 or not audio_clip.exists():
                raise RuntimeError(
                    (res_clip.stderr or "Falha ao criar clip de calibracao.").strip()
                )

            t0 = time.time()
            _ = model.transcribe(
                str(audio_clip),
                language=language,
                fp16=False,
                verbose=False,
                temperature=0,
                beam_size=5,
                no_speech_threshold=0.4,
                logprob_threshold=-0.8,
                compression_ratio_threshold=2.0,
                condition_on_previous_text=False,
            )
            t_clip = max(0.1, time.time() - t0)

            factor = t_clip / float(clip_len)
            est_total_time = factor * total_sec

            log("Estimativa: ~{0:.2f}x do tempo real.".format(factor))
            log(
                "Duracao audio: {0} | Tempo estimado: {1}\n".format(
                    fmt_hhmmss(total_sec), fmt_hhmmss(est_total_time)
                )
            )

        except Exception as est_err:
            est_total_time = 0.0
            log("Aviso: nao foi possivel calcular a estimativa com calibracao.")
            log("O app vai continuar transcrevendo normalmente, so sem ETA preciso.")
            log("Detalhe: " + str(est_err) + "\n")

        try:
            if audio_clip.exists():
                audio_clip.unlink()
        except Exception:
            pass

        stop_evt = threading.Event()
        start_time = time.time()

        def progress_thread():
            while not stop_evt.is_set():
                elapsed = time.time() - start_time
                if est_total_time and est_total_time > 0:
                    pct = min(99.0, (elapsed / est_total_time) * 100.0)
                    remaining = max(0.0, est_total_time - elapsed)
                else:
                    pct = 0.0
                    remaining = 0.0
                progress(pct, remaining, elapsed)
                time.sleep(0.5)

        th = threading.Thread(target=progress_thread, daemon=True)
        th.start()

        # 4) Transcrição real
        log("Transcrevendo (barra/ETA conforme disponivel)...")
        result = model.transcribe(
            str(audio_temp),
            language=language,
            fp16=False,
            verbose=False,
            temperature=0,
            beam_size=5,
            no_speech_threshold=0.4,
            logprob_threshold=-0.8,
            compression_ratio_threshold=2.0,
            condition_on_previous_text=False,
        )

        stop_evt.set()
        progress(100.0, 0.0, time.time() - start_time)
        log("Transcricao finalizada.\n")

        # 5) Markdown
        stage("finalize")
        log("Gerando Markdown e limpando repeticoes...")

        linhas_limpas = []
        ultima_fala = ""

        for segment in result.get("segments", []):
            fala_atual = (segment.get("text", "") or "").strip()
            if fala_atual != ultima_fala and len(fala_atual) > 2:
                tempo = format_timestamp(segment.get("start", 0))
                linhas_limpas.append(f"**[{tempo}]** {fala_atual}\n\n")
                ultima_fala = fala_atual

        with open(md_out, "w", encoding="utf-8") as f:
            f.write("# Documentacao Tecnica: " + video_p.name + "\n\n")
            f.writelines(linhas_limpas)

        log("Markdown gerado: " + str(md_out) + "\n")

        if not keep_audio:
            try:
                if audio_temp.exists():
                    audio_temp.unlink()
            except Exception:
                pass
        else:
            log("Audio mantido em: " + str(audio_temp))

        done(True, str(md_out))

    except Exception as e:
        done(False, str(e))


# =========================================================
# UI (ttkbootstrap) - CORRIGIDA
# =========================================================
class App(tb.Window):
    def __init__(self):
        super().__init__(themename=APP_THEME)

        self.title("Automacao de Manuais - TOTVS")
        self.geometry("640x620")
        self.minsize(640, 620)

        self.proc = None
        self.queue = None

        # Header moderno (usa estilos do tema, sem mexer em self.style)
        header = tb.Frame(self, padding=14, bootstyle="primary")
        header.pack(fill=X)

        tb.Label(
            header,
            text="Gerador de Documentacao",
            font=("Segoe UI", 18, "bold"),
            bootstyle="inverse-primary",
        ).pack(side=LEFT)

        tb.Label(
            header,
            text="Círculo Saúde",
            font=("Segoe UI", 10),
            bootstyle="inverse-primary",
        ).pack(side=RIGHT)

        body = tb.Frame(self, padding=(16, 14))
        body.pack(fill=BOTH, expand=True)

        # Botões
        btn_frame = tb.Frame(body)
        btn_frame.pack(pady=8)

        self.btn_video = tb.Button(
            btn_frame,
            text="1. Escolher Video e Extrair Texto",
            bootstyle="primary",
            width=44,
            command=self.on_choose_video,
        )
        self.btn_video.grid(row=0, column=0, padx=6, pady=6)

        self.btn_word = tb.Button(
            btn_frame,
            text="2. Escolher Texto e Gerar Word (.docx)",
            bootstyle="warning",
            width=44,
            command=self.on_choose_text_to_word,
        )
        self.btn_word.grid(row=1, column=0, padx=6, pady=6)

        self.btn_cancel = tb.Button(
            btn_frame,
            text="Cancelar Processo",
            bootstyle="danger",
            width=44,
            command=self.on_cancel,
        )
        self.btn_cancel.grid(row=2, column=0, padx=6, pady=6)

        # Opções
        opt_frame = tb.Frame(body)
        opt_frame.pack(pady=(6, 8))

        self.keep_audio_var = tk.BooleanVar(value=False)
        tb.Checkbutton(
            opt_frame,
            text="Manter audio gerado (MP3)",
            variable=self.keep_audio_var,
            bootstyle="secondary",
        ).pack()

        # Status / ETA
        self.status_var = tk.StringVar(value="Aguardando nova tarefa...")
        tb.Label(
            body, textvariable=self.status_var, font=("Segoe UI", 10, "bold")
        ).pack(pady=(8, 2))

        self.eta_var = tk.StringVar(value="")
        tb.Label(body, textvariable=self.eta_var, font=("Segoe UI", 9)).pack(
            pady=(0, 10)
        )

        # Barra de progresso
        self.progress = tb.Progressbar(
            body, mode="indeterminate", length=580, bootstyle="success-striped"
        )
        self.progress.pack(pady=(0, 10))

        # Log
        log_frame = tb.Labelframe(body, text="Log", padding=10, bootstyle="secondary")
        log_frame.pack(fill=BOTH, expand=True)

        self.txt_log = tk.Text(
            log_frame,
            height=16,
            wrap="word",
            bg="#0E0E0E",
            fg="white",
            insertbackground="white",
        )
        self.txt_log.pack(side=LEFT, fill=BOTH, expand=True)

        scroll = tb.Scrollbar(
            log_frame, command=self.txt_log.yview, bootstyle="secondary-round"
        )
        scroll.pack(side=RIGHT, fill=Y)
        self.txt_log.configure(yscrollcommand=scroll.set)

        self.log("App carregado. Clique em 'Escolher Video' para iniciar.\n")
        self.set_busy(False)

    def log(self, msg):
        self.txt_log.insert(
            "end", str(msg) + ("\n" if not str(msg).endswith("\n") else "")
        )
        self.txt_log.see("end")
        self.update_idletasks()

    def set_busy(self, busy):
        if busy:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
            self.btn_video.configure(state=DISABLED)
            self.btn_word.configure(state=DISABLED)
            self.btn_cancel.configure(state=NORMAL)
        else:
            self.progress.stop()
            self.progress.configure(mode="indeterminate")
            self.btn_video.configure(state=NORMAL)
            self.btn_word.configure(state=NORMAL)
            self.btn_cancel.configure(state=DISABLED)

    def set_progress(self, pct, eta_seconds, elapsed_seconds):
        if eta_seconds and eta_seconds > 0:
            if str(self.progress["mode"]) != "determinate":
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=100)
            self.progress["value"] = max(0.0, min(100.0, float(pct)))
            self.eta_var.set(
                "Progresso: {0:5.1f}% | Decorrido: {1} | Restante (estimado): {2}".format(
                    float(pct), fmt_hhmmss(elapsed_seconds), fmt_hhmmss(eta_seconds)
                )
            )
        else:
            if str(self.progress["mode"]) != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
            self.eta_var.set(
                "Decorrido: {0} | Estimativa indisponivel".format(
                    fmt_hhmmss(elapsed_seconds)
                )
            )

    def on_choose_video(self):
        if self.proc is not None and self.proc.is_alive():
            messagebox.showwarning(
                "Em andamento",
                "Ja existe um processo rodando. Cancele antes de iniciar outro.",
            )
            return

        video = choose_video()
        if not video:
            return

        try:
            ffmpeg_bin = find_ffmpeg()
        except Exception as e:
            messagebox.showerror("Erro", str(e))
            self.log("ERRO: " + str(e))
            return

        self.status_var.set("Processando video... aguarde")
        self.eta_var.set("")
        self.log("\nIniciando processamento...\n")
        self.set_busy(True)

        self.queue = mp.Queue()
        self.proc = mp.Process(
            target=worker_transcribe,
            args=(
                self.queue,
                video,
                ffmpeg_bin,
                "small",
                "pt",
                bool(self.keep_audio_var.get()),
            ),
            daemon=True,
        )
        self.proc.start()

        self.after(100, self.poll_queue)

    def poll_queue(self):
        if self.queue is None:
            return

        try:
            while True:
                item = self.queue.get_nowait()

                if item[0] == "log":
                    self.log(item[1])

                elif item[0] == "stage":
                    st = item[1]
                    if st == "ffmpeg":
                        self.status_var.set("Extraindo audio...")
                    elif st == "model":
                        self.status_var.set("Carregando modelo...")
                    elif st == "transcribe":
                        self.status_var.set("Transcrevendo...")
                    elif st == "finalize":
                        self.status_var.set("Finalizando...")
                    else:
                        self.status_var.set("Processando...")

                elif item[0] == "progress":
                    pct, eta_sec, elapsed = item[1], item[2], item[3]
                    self.set_progress(pct, eta_sec, elapsed)

                elif item[0] == "done":
                    ok, payload = item[1], item[2]
                    self.set_busy(False)
                    self.eta_var.set("")

                    if ok:
                        self.status_var.set("Concluido")
                        self.log("\nFinalizado!\nArquivo: " + str(payload) + "\n")
                        messagebox.showinfo(
                            "Concluido", "Transcricao gerada:\n" + str(payload)
                        )
                    else:
                        self.status_var.set("Erro")
                        self.log("\nERRO:\n" + str(payload) + "\n")
                        messagebox.showerror("Erro", str(payload))

                    self.proc = None
                    self.queue = None
                    return

        except Exception:
            pass

        if self.proc is not None and self.proc.is_alive():
            self.after(150, self.poll_queue)
        else:
            self.set_busy(False)
            self.status_var.set("Parou inesperadamente")
            self.eta_var.set("")
            self.log("\nProcesso finalizou sem retorno.\n")
            self.proc = None
            self.queue = None

    def on_cancel(self):
        if self.proc is not None and self.proc.is_alive():
            self.log("\nCancelando processo...\n")
            try:
                self.proc.terminate()
            except Exception:
                pass

            self.proc = None
            self.queue = None
            self.set_busy(False)
            self.status_var.set("Cancelado")
            self.eta_var.set("")
            messagebox.showinfo("Cancelado", "Processo cancelado.")
        else:
            messagebox.showinfo("Cancelar", "Nenhum processo em andamento.")

    def on_choose_text_to_word(self):
        path = choose_text_file()
        if not path:
            return

        try:
            from docx import Document
        except Exception:
            messagebox.showerror(
                "Dependencia faltando",
                "Instale python-docx:\n\npython -m pip install python-docx",
            )
            return

        p = Path(path)
        out = p.with_suffix(".docx")

        try:
            doc = Document()
            doc.add_heading("Documentacao Tecnica: " + p.name, level=1)

            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    doc.add_paragraph(line)

            doc.save(out)
            messagebox.showinfo("Concluido", "Word gerado:\n" + str(out))
            self.log("\nWord gerado: " + str(out) + "\n")

        except Exception as e:
            messagebox.showerror("Erro", str(e))
            self.log("ERRO: " + str(e))


def main():
    mp.freeze_support()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
