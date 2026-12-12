# Local Linux build context containing the host Node binary and npm installation.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY node /usr/local/bin/node
COPY clients /opt/agents
RUN mkdir -p /root/.nvm && touch /root/.nvm/nvm.sh && \
    ln -s /opt/agents/node_modules/.bin/qwen /usr/local/bin/qwen && \
    ln -s /opt/agents/node_modules/.bin/kimi /usr/local/bin/kimi && \
    qwen --version && kimi --version
