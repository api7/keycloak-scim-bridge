# Build from the repository root (the build context is python/):
#   docker build -t <registry>/keycloak-scim-bridge:<tag> python
FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.13-slim
COPY --from=build /install /usr/local
USER 65532:65532
ENTRYPOINT ["keycloak-scim-bridge"]
CMD ["--config", "/etc/keycloak-scim-bridge/config.yaml"]
