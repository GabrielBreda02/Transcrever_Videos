# Transcrever_Videos
🎥 Gerador de Documentação (Vídeo → Texto) — TOTVS / Treinamentos
📌 Visão geral
Este aplicativo foi criado para apoiar times de suporte, implantação e documentação, automatizando a criação de manuais técnicos a partir de vídeos (ex.: treinamentos, gravações de reuniões e demonstrações). O fluxo é simples: o usuário seleciona um vídeo, o sistema extrai e otimiza o áudio e então executa a transcrição automática em português, gerando um arquivo Markdown (.md) com timestamps.
✅ Como funciona (pipeline)

Seleção do vídeo pela interface
Extração do áudio com FFmpeg
Otimização do áudio:

conversão para 16kHz / mono
remoção de silêncios longos (reduz tempo e ruído)


Transcrição com OpenAI Whisper (modelo small)
Geração do .md com marcação de tempo e limpeza de repetições simples

✨ Funcionalidades

Interface gráfica moderna e intuitiva
Log detalhado do processo na tela
Progresso com estimativa de tempo restante (ETA)
Cancelamento do processamento
Saída em Markdown (.md) com timestamps
Distribuição facilitada via PyInstaller (pasta pronta para zip/compartilhamento)

📄 Saída
O arquivo .md é gerado com o mesmo nome do vídeo e inclui:

título com o nome do arquivo de origem
lista de falas com timestamps (ex.: [00:12:34] …)


Por padrão, o .md é salvo na mesma pasta do vídeo (isso pode ser alterado para uma pasta OUTPUT_MD se desejado).

🛠️ Tecnologias utilizadas

Python
FFmpeg (extração/otimização do áudio)
OpenAI Whisper (transcrição)
Tkinter/ttkbootstrap (interface gráfica)
PyInstaller (empacotamento e distribuição)
