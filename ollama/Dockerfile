# Servidor de LLM local. Versão fixa pelo mesmo motivo do requirements.txt com ==:
# `latest` muda sem aviso e o projeto deixa de ser reproduzível.
FROM ollama/ollama:0.40.17

# Quem baixa os modelos (HTTPS até registry.ollama.ai) é este servidor, não o CLI.
# Atrás de proxy com inspeção de TLS (Zscaler), o download falha com
# "x509: certificate signed by unknown authority" sem o certificado aqui.
# Sem proxy, a pasta fica vazia e este passo não faz nada.
COPY certs/ /usr/local/share/ca-certificates/
RUN update-ca-certificates
