FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0 AS build
ARG TARGETARCH
WORKDIR /src
COPY src/FluentControl.FcsHost/ src/FluentControl.FcsHost/
COPY src/FluentControl.FcsGateway/*.cs src/FluentControl.FcsGateway/
COPY tools/gateway-scripts/ tools/gateway-scripts/
COPY tools/fcs-manager/ tools/fcs-manager/
RUN dotnet publish src/FluentControl.FcsHost/FluentControl.FcsHost.csproj -c Release -a $TARGETARCH --self-contained false -o /out

FROM mcr.microsoft.com/dotnet/aspnet:10.0 AS runtime
WORKDIR /app
COPY LICENSE LICENSE-MIT-LEGACY.md ./
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*

# Optional target. Only the reader credential is shared, never the Gateway data volume.
FROM runtime AS history
RUN apt-get update && apt-get install -y --no-install-recommends python3-cryptography && rm -rf /var/lib/apt/lists/*
RUN install -d -m 0700 -o "$APP_UID" -g "$APP_UID" /data /history
COPY tools/gateway-adapters/common.py tools/gateway-adapters/cloud_link.py tools/gateway-adapters/gateway_mount.py tools/gateway-adapters/history_store.py tools/gateway-adapters/history_agent.py ./
RUN python3 -B -c 'import history_agent, cryptography'
USER $APP_UID
ENTRYPOINT ["sh", "-c", "umask 077 && exec python3 -B /app/history_agent.py \"$@\"", "fcs-history"]
CMD ["run", "/history/journal"]

FROM runtime AS gateway
COPY --from=build /out/ ./
RUN install -d -m 0700 -o "$APP_UID" -g "$APP_UID" /data /reader
USER $APP_UID
ENV FCS_PYTHON=/usr/bin/python3 FCS_DATA=/data ASPNETCORE_URLS=http://+:8080
EXPOSE 8080
ENTRYPOINT ["dotnet", "FluentControl.FcsHost.dll"]
