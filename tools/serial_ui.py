#!/usr/bin/env python3
"""Interface serial da luva: substitui o Monitor Serial, mostra os dados,
envia comandos e toca audio quando um gesto e reconhecido.

Cadeia:

    ESP32 --USB--> este programa --+--> painel de log
                                   +--> sequencia de gestos
                                   +--> sounds/<gesto>.wav (ou bipe)

Regra importante: so um programa pode ser dono da porta COM. Enquanto este
programa estiver conectado, o Monitor Serial da Arduino IDE precisa ficar
FECHADO (e vice-versa).

Dependencia unica: pyserial  ->  python -m pip install pyserial

Uso:
    python tools/serial_ui.py
    python tools/serial_ui.py COM4
    python tools/serial_ui.py --self-test      (testes, sem janela e sem COM)
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    TK_AVAILABLE = True
except Exception:  # pragma: no cover - so acontece sem Tk instalado
    TK_AVAILABLE = False

try:
    import winsound

    AUDIO_AVAILABLE = True
except ImportError:  # pragma: no cover - fora do Windows
    winsound = None
    AUDIO_AVAILABLE = False

try:
    import serial
    from serial.tools import list_ports

    SERIAL_AVAILABLE = True
except ImportError:  # pragma: no cover - pyserial nao instalado
    serial = None
    list_ports = None
    SERIAL_AVAILABLE = False


BAUD = 115200
ROOT = Path(__file__).resolve().parents[1]
SOUNDS_DIR = ROOT / "sounds"
LOGS_DIR = ROOT / "logs"

# Frequencias de reserva, usadas quando sounds/<gesto>.wav nao existe.
# Cada gesto tem um tom proprio para dar para distinguir de ouvido.
BEEP_HZ = {
    "OI": 880,
    "SOU": 760,
    "F": 640,
    "L": 560,
    "A": 480,
    "V": 400,
    "I": 340,
}

BEEP_MS = 140


def parse_line(line: str) -> tuple[str, str]:
    """Classifica uma linha recebida da ESP32.

    Devolve (tipo, conteudo). Tipos:
      comment  -> "# ..." (diagnostico do firmware)
      gesture  -> "GESTO=OI ..."           conteudo = token
      sequence -> "SEQUENCIA=OI SOU FLAVI" conteudo = texto
      rejected -> "NAO_RECONHECIDO ..."
      error    -> "ERRO: ..."
      header   -> cabecalho CSV
      data     -> linha de dados CSV
      blank    -> linha vazia
    """
    line = line.rstrip("\r\n")

    if not line.strip():
        return ("blank", "")

    if line.startswith("#"):
        return ("comment", line[1:].strip())

    if line.startswith("GESTO="):
        rest = line[len("GESTO="):].strip()
        token = rest.split(" ")[0] if rest else ""
        return ("gesture", token)

    if line.startswith("SEQUENCIA="):
        return ("sequence", line[len("SEQUENCIA="):].strip())

    if line.startswith("NAO_RECONHECIDO"):
        return ("rejected", line)

    if line.startswith("ERRO"):
        return ("error", line)

    if line.startswith("session_id,"):
        return ("header", line)

    return ("data", line)


def sound_path(token: str) -> Path:
    """Caminho do WAV do gesto. Nome do arquivo = token em minusculas."""
    return SOUNDS_DIR / (token.strip().lower() + ".wav")


def play_gesture(token: str, quiet: bool = False) -> str:
    """Toca o audio do gesto e devolve o que foi feito (para o painel)."""
    path = sound_path(token)

    if not quiet and AUDIO_AVAILABLE and path.is_file():
        try:
            winsound.PlaySound(
                str(path), winsound.SND_FILENAME | winsound.SND_ASYNC
            )
            return f"{path.name}"
        except RuntimeError:
            pass

    if not quiet and AUDIO_AVAILABLE:
        frequency = BEEP_HZ.get(token.strip().upper())
        if frequency:
            try:
                winsound.Beep(frequency, BEEP_MS)
                return f"bipe {frequency} Hz ({token})"
            except RuntimeError:
                pass

    return f"sem audio para {token}"


def available_ports() -> list[str]:
    if not SERIAL_AVAILABLE:
        return []
    return [p.device for p in list_ports.comports()]


class SerialApp:
    """Janela principal. So a thread da interface toca nos widgets."""

    def __init__(self, root: "tk.Tk", port_hint: str | None = None) -> None:
        self.root = root
        self.serial_port = None
        self.reader_thread: threading.Thread | None = None
        self.stop_reader = threading.Event()
        self.incoming: queue.Queue[tuple[str, str]] = queue.Queue()
        self.log_file = None
        self.log_path: Path | None = None
        self.last_gesture = ""

        root.title("Luva Tradutora de Libras — monitor serial")
        root.geometry("880x620")
        root.minsize(720, 480)

        self._build_ui(port_hint)
        self._pump()

    # ---------------- interface ----------------

    def _build_ui(self, port_hint: str | None) -> None:
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")

        ttk.Label(top, text="Porta:").pack(side="left")

        self.port_var = tk.StringVar(value=port_hint or "")
        self.port_box = ttk.Combobox(
            top, textvariable=self.port_var, width=12, values=available_ports()
        )
        self.port_box.pack(side="left", padx=(4, 4))

        ttk.Button(top, text="Atualizar", command=self._refresh_ports).pack(
            side="left"
        )

        self.connect_button = ttk.Button(
            top, text="Conectar", command=self._toggle_connection
        )
        self.connect_button.pack(side="left", padx=(8, 4))

        self.record_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            top, text="Gravar log", variable=self.record_var
        ).pack(side="left", padx=(12, 4))

        self.autoscroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            top, text="Rolagem automatica", variable=self.autoscroll_var
        ).pack(side="left", padx=(8, 4))

        ttk.Button(top, text="Limpar", command=self._clear_log).pack(side="right")

        self.text = ScrolledText(
            self.root, wrap="none", height=22, font=("Consolas", 9)
        )
        self.text.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.text.configure(state="disabled")

        self.text.tag_configure("comment", foreground="#666666")
        self.text.tag_configure("gesture", foreground="#0a7a0a")
        self.text.tag_configure("rejected", foreground="#b36b00")
        self.text.tag_configure("error", foreground="#b00020")
        self.text.tag_configure("header", foreground="#1a4fa0")

        buttons = ttk.Frame(self.root, padding=(6, 0))
        buttons.pack(fill="x")

        for label, command in (
            ("DEMO", "DEMO"),
            ("GO", "GO"),
            ("stop", "stop"),
            ("STATUS", "STATUS"),
            ("GESTOS", "GESTOS"),
            ("ALVO", "ALVO"),
            ("ANELAR", "ANELAR"),
            ("HELP", "HELP"),
        ):
            ttk.Button(
                buttons, text=label, width=8, command=lambda c=command: self._send(c)
            ).pack(side="left", padx=2)

        entry_row = ttk.Frame(self.root, padding=6)
        entry_row.pack(fill="x")

        ttk.Label(entry_row, text="Comando:").pack(side="left")

        self.command_var = tk.StringVar()
        self.entry = ttk.Entry(entry_row, textvariable=self.command_var)
        self.entry.pack(side="left", fill="x", expand=True, padx=(4, 4))
        self.entry.bind("<Return>", lambda _event: self._send_entry())

        ttk.Button(entry_row, text="Enviar", command=self._send_entry).pack(
            side="left"
        )

        status = ttk.Frame(self.root, padding=(6, 0, 6, 6))
        status.pack(fill="x")

        self.gesture_var = tk.StringVar(value="gesto: —")
        self.sequence_var = tk.StringVar(value="sequencia: —")
        self.audio_var = tk.StringVar(value="audio: —")

        ttk.Label(status, textvariable=self.gesture_var).pack(side="left")
        ttk.Label(status, textvariable=self.sequence_var).pack(
            side="left", padx=(16, 0)
        )
        ttk.Label(status, textvariable=self.audio_var).pack(side="right")

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.entry.focus_set()

    # ---------------- conexao ----------------

    def _refresh_ports(self) -> None:
        ports = available_ports()
        self.port_box.configure(values=ports)
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def _toggle_connection(self) -> None:
        if self.serial_port is not None:
            self._disconnect()
        else:
            self._connect()

    def _connect(self) -> None:
        if not SERIAL_AVAILABLE:
            messagebox.showerror(
                "pyserial ausente",
                "Instale a dependencia:\n\n"
                "    python -m pip install pyserial",
            )
            return

        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning("Porta", "Escolha a porta COM da ESP32.")
            return

        try:
            self.serial_port = serial.Serial(port, BAUD, timeout=0.2)
        except serial.SerialException as exc:
            self.serial_port = None
            messagebox.showerror(
                "Nao foi possivel abrir " + port,
                f"{exc}\n\n"
                "Feche o Monitor Serial da Arduino IDE (so um programa pode\n"
                "ser dono da porta) e confira o cabo USB.",
            )
            return

        self.stop_reader.clear()
        self.reader_thread = threading.Thread(
            target=self._reader_loop, daemon=True
        )
        self.reader_thread.start()

        self.connect_button.configure(text="Desconectar")
        self._append(f"# conectado em {port} a {BAUD} baud\n", "comment")

        if self.record_var.get():
            self._start_log()

    def _disconnect(self) -> None:
        self.stop_reader.set()

        if self.serial_port is not None:
            try:
                self.serial_port.close()
            except Exception:
                pass
            self.serial_port = None

        self.reader_thread = None
        self.connect_button.configure(text="Conectar")
        self._stop_log()
        self._append("# desconectado\n", "comment")

    def _reader_loop(self) -> None:
        """Thread de leitura: nunca toca nos widgets, so enfileira."""
        while not self.stop_reader.is_set() and self.serial_port is not None:
            try:
                raw = self.serial_port.readline()
            except Exception as exc:  # desconexao no meio da leitura
                self.incoming.put(("__closed__", str(exc)))
                return

            if not raw:
                continue

            self.incoming.put(("__line__", raw.decode("utf-8", errors="replace")))

    # ---------------- log em arquivo ----------------

    def _start_log(self) -> None:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.log_path = LOGS_DIR / f"serial-{stamp}.txt"
        self.log_file = self.log_path.open("w", encoding="utf-8")
        self._append(f"# gravando em {self.log_path}\n", "comment")

    def _stop_log(self) -> None:
        if self.log_file is not None:
            self.log_file.close()
            self.log_file = None
            if self.log_path is not None:
                self._append(f"# log salvo em {self.log_path}\n", "comment")

    # ---------------- envio ----------------

    def _send_entry(self) -> None:
        text = self.command_var.get().strip()
        self.command_var.set("")
        # Enter vazio manda GO: e o gatilho da demo (20 amostras).
        self._send(text if text else "GO")

    def _send(self, command: str) -> bool:
        if self.serial_port is None:
            self.audio_var.set("audio: nao conectado")
            return False

        try:
            self.serial_port.write((command + "\n").encode("ascii", "ignore"))
            self.serial_port.flush()
        except Exception as exc:
            self.audio_var.set(f"audio: erro de envio ({exc})")
            return False

        self._append(f"> {command}\n", "header")
        return True

    # ---------------- recepcao ----------------

    def _pump(self) -> None:
        """Drena a fila na thread da interface."""
        try:
            while True:
                kind, payload = self.incoming.get_nowait()

                if kind == "__line__":
                    self._handle_line(payload)
                elif kind == "__closed__":
                    self._append(f"# conexao encerrada: {payload}\n", "error")
                    self._disconnect()

        except queue.Empty:
            pass

        self.root.after(40, self._pump)

    def _handle_line(self, line: str) -> None:
        kind, payload = parse_line(line)

        if kind == "blank":
            return

        if self.log_file is not None:
            self.log_file.write(line if line.endswith("\n") else line + "\n")
            self.log_file.flush()

        if kind == "gesture":
            self.last_gesture = payload
            self.gesture_var.set(f"gesto: {payload}")
            self.audio_var.set("audio: " + play_gesture(payload))
            self._append(line.rstrip("\r\n") + "\n", "gesture")
            return

        if kind == "sequence":
            self.sequence_var.set(f"sequencia: {payload}")
            self._append(line.rstrip("\r\n") + "\n", "gesture")
            return

        self._append(
            line if line.endswith("\n") else line + "\n",
            {
                "comment": "comment",
                "rejected": "rejected",
                "error": "error",
                "header": "header",
            }.get(kind, ""),
        )

    def _append(self, text: str, tag: str) -> None:
        self.text.configure(state="normal")
        self.text.insert("end", text, tag)
        self.text.configure(state="disabled")

        if self.autoscroll_var.get():
            self.text.see("end")

    def _clear_log(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    # ---------------- encerramento ----------------

    def _on_close(self) -> None:
        if self.serial_port is not None:
            self._disconnect()
        self.root.destroy()


# ---------------- testes sem hardware ----------------

def self_test() -> int:
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if not condition:
            failures += 1
            print(f"FALHOU: {name}")
        else:
            print(f"ok: {name}")

    cases = [
        ("GESTO=OI angulo=4 segundo=49\r\n", "gesture", "OI"),
        ("GESTO=SOU angulo=7 segundo=30", "gesture", "SOU"),
        ("SEQUENCIA=OI SOU FLAVI", "sequence", "OI SOU FLAVI"),
        ("NAO_RECONHECIDO angulo=41 segundo=44 limite=30 folga=3", "rejected", None),
        ("ERRO: envie DEMO primeiro.", "error", None),
        ("# capturando 20 amostras (~1 s); mantenha a pose", "comment", None),
        ("session_id,sample_id,timestamp_ms", "header", None),
        ("1,0,22032,0,,1,0", "data", None),
        ("   ", "blank", ""),
    ]

    for line, expected_kind, expected_payload in cases:
        kind, payload = parse_line(line)
        check(f"parse {line!r}", kind == expected_kind)
        if expected_payload is not None:
            check(f"payload {line!r}", payload == expected_payload)

    for token in BEEP_HZ:
        path = sound_path(token)
        check(f"nome do arquivo {token}", path.name == token.lower() + ".wav")
        check(f"bipe existe {token}", token in BEEP_HZ)

    check("silencio nao toca", play_gesture("OI", quiet=True).startswith("sem audio"))
    check("token desconhecido", play_gesture("ZZZ", quiet=True).startswith("sem audio"))

    print(f"\n{'FALHAS: ' + str(failures) if failures else 'todos os testes passaram'}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Monitor serial da luva com audio por gesto."
    )
    parser.add_argument("port", nargs="?", help="porta serial, ex.: COM4")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="roda os testes internos sem abrir janela nem porta serial",
    )
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    if not TK_AVAILABLE:
        print("tkinter indisponivel; use o Python oficial do python.org.", file=sys.stderr)
        return 1

    if not SERIAL_AVAILABLE:
        print(
            "pyserial ausente. Instale com:\n\n    python -m pip install pyserial\n",
            file=sys.stderr,
        )

    root = tk.Tk()
    SerialApp(root, args.port)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
