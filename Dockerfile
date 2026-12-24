# Dependabot pins the base images (.github/dependabot.yml): it keeps a digest up to date once a tag has one.
FROM node:22-bookworm-slim AS webui
WORKDIR /build/webui
COPY webui/package.json webui/package-lock.json ./
RUN npm ci
COPY webui/ ./
COPY examples/flows/gaid.json /build/examples/flows/gaid.json
RUN npm run build

# setuptools is downloaded and runs only here, the final image gets the finished wheel
FROM python:3.12-slim-bookworm AS wheel
WORKDIR /build
COPY pyproject.toml LICENSE ./
COPY src/ ./src/
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheel .

FROM python:3.12-slim-bookworm
WORKDIR /app
COPY --from=wheel /wheel/ /tmp/wheel/
RUN pip install --no-cache-dir --no-index /tmp/wheel/*.whl \
    && rm -r /tmp/wheel \
    && mkdir -p /var/lib/dmtrigger /run/dmtrigger \
    && chown 10001:10001 /var/lib/dmtrigger /run/dmtrigger
COPY --from=webui /build/webui/dist /app/webui/dist
USER 10001:10001
ENTRYPOINT ["dmtrigger"]
CMD ["serve", "--account", "/etc/dmtrigger/account.toml", "--secrets", "/etc/dmtrigger/secrets"]
