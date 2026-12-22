FROM node:25-bookworm-slim AS webui
WORKDIR /build/webui
COPY webui/package.json webui/package-lock.json ./
RUN npm ci
COPY webui/ ./
COPY examples/flows/gaid.json /build/examples/flows/gaid.json
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /app
COPY pyproject.toml LICENSE ./
COPY src/ ./src/
RUN pip install --no-cache-dir . \
    && mkdir -p /var/lib/dmtrigger /run/dmtrigger \
    && chown 10001:10001 /var/lib/dmtrigger /run/dmtrigger
COPY --from=webui /build/webui/dist /app/webui/dist
USER 10001:10001
ENTRYPOINT ["dmtrigger"]
CMD ["serve", "--account", "/etc/dmtrigger/account.toml", "--secrets", "/etc/dmtrigger/secrets"]
