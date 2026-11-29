# Ferramentas de bancada

## `serial_ui.py` — monitor serial com áudio

Interface que substitui o Monitor Serial da Arduino IDE: mostra tudo o que a
ESP32 envia, permite enviar comandos e **toca um som quando um gesto é
reconhecido**.

### Instalação (uma vez)

```powershell
python -m pip install pyserial
```

`tkinter` e `winsound` já vêm no Python oficial do Windows — não precisa
instalar mais nada.

### Uso

```powershell
python tools/serial_ui.py
python tools/serial_ui.py COM4          # já abre tentando essa porta
python tools/serial_ui.py --self-test   # testes, sem janela e sem porta
```

1. Escolha a porta COM e clique em **Conectar**.
2. Clique em **DEMO** (liga a demo no firmware).
3. Segure a pose e aperte **Enter** (ou o botão **GO**) — 20 amostras, ~1,3 s.
4. Se o gesto for reconhecido, o painel mostra `gesto: OI` e o áudio toca.
5. **stop** encerra e mostra a sequência acumulada.

### ⚠️ Uma porta, um dono

Enquanto este programa estiver conectado, o **Monitor Serial da Arduino IDE
precisa estar fechado**. Dois programas não podem ler a mesma COM. É por isso
que o `GO` passou a ser enviado por aqui (Enter) em vez de ser digitado no
Monitor.

### Botões

| Botão | Envia | Para quê |
|---|---|---|
| DEMO | `DEMO` | liga a demo dos 7 gestos |
| GO | `GO` | captura 20 amostras e classifica |
| stop | `stop` | encerra e imprime `SEQUENCIA=` |
| STATUS | `STATUS` | estado dos canais e do MPU |
| GESTOS | `GESTOS` | alvos medidos, pior par e janela de cada gesto |
| ALVO | `ALVO` | ângulo ao vivo de cada gesto (guia de pose) |
| ANELAR | `ANELAR` | mede o curso do flexível do anelar (10 s) |
| HELP | `HELP` | lista de comandos do firmware |

O campo de comando aceita qualquer coisa: `START`, `PAUSE`, `CALIBRATE
polegar OPEN`, `CONFIG`, etc. **Enter com o campo vazio manda `GO`.**

### Áudio

Para cada gesto o programa procura `sounds/<gesto>.wav`, com o nome em
minúsculas:

```
sounds/oi.wav   sounds/sou.wav   sounds/f.wav   sounds/l.wav
sounds/a.wav    sounds/v.wav     sounds/i.wav
```

Se o arquivo não existir, ele toca um **bipe com tom próprio** para aquele
gesto (880 Hz para OI, 760 para SOU, 640 F, 560 L, 480 A, 400 V, 340 I) — dá
para testar o fluxo inteiro antes de gravar as vozes. Quando você colocar os
WAVs, eles passam a tocar automaticamente, sem mexer no código.

Formato recomendado: WAV, PCM 16 bits, 44,1 kHz, mono, menos de 2 s.

### Gravar log

Marque **Gravar log** antes de conectar. Tudo o que chega da serial é gravado
em `logs/serial-AAAAMMDD-HHMMSS.txt`, com os carimbos de tempo do Monitor
Serial já removidos — é o formato que o firmware emite e que serve para
analisar gestos depois.

### Cores do painel

| Cor | Origem |
|---|---|
| cinza | `# ...` (diagnóstico do firmware) |
| verde | `GESTO=` e `SEQUENCIA=` |
| laranja | `NAO_RECONHECIDO` |
| vermelho | `ERRO` |
| azul | cabeçalho CSV e comandos enviados |

### Testes internos

```powershell
python tools/serial_ui.py --self-test
```

Valida o parser das linhas (`GESTO=`, `SEQUENCIA=`, `NAO_RECONHECIDO`, `ERRO`,
CSV), o mapeamento gesto → arquivo de som e o caminho de silêncio. Não abre
janela nem porta serial.
