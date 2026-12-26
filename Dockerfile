FROM nginx:alpine

ARG TYPST_VERSION=0.15.1
ARG TYPST_SHA256=a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c

RUN apk add --no-cache python3 curl xz ca-certificates fontconfig font-inter font-jetbrains-mono font-dejavu \
  && curl -fsSL "https://github.com/typst/typst/releases/download/v${TYPST_VERSION}/typst-x86_64-unknown-linux-musl.tar.xz" -o /tmp/typst.tar.xz \
  && echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c - \
  && tar -xf /tmp/typst.tar.xz -C /tmp \
  && mv /tmp/typst-x86_64-unknown-linux-musl/typst /usr/local/bin/typst \
  && chmod +x /usr/local/bin/typst \
  && rm -rf /tmp/typst* \
  && mkdir -p /usr/share/fonts/truetype/flightdeck \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/SpaceGrotesk.ttf || true) \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/unifrakturmaguntia/UnifrakturMaguntia-Book.ttf" -o /usr/share/fonts/truetype/flightdeck/UnifrakturMaguntia-Book.ttf || true) \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/unifrakturcook/UnifrakturCook-Bold.ttf" -o /usr/share/fonts/truetype/flightdeck/UnifrakturCook-Bold.ttf || true) \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/barlow/Barlow-Regular.ttf" -o /usr/share/fonts/truetype/flightdeck/Barlow-Regular.ttf || true) \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/barlow/Barlow-Bold.ttf" -o /usr/share/fonts/truetype/flightdeck/Barlow-Bold.ttf || true) \
  && (curl -fsSL "https://raw.githubusercontent.com/google/fonts/main/ofl/lora/Lora-Italic%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/Lora-Italic.ttf || true) \
  && (fc-cache -f || true)

WORKDIR /app

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY stitch_spatialops_flightdeck_dashboard/ /usr/share/nginx/html/
COPY backend/ /app/backend/
COPY cad/ /app/cad/
COPY templates/ /app/templates/
COPY scripts/ /app/scripts/

RUN sed -i 's/\r$//' /app/scripts/*.sh /app/scripts/*.py /app/backend/*.py && chmod +x /app/scripts/*.sh /app/scripts/*.py /app/backend/app.py && mkdir -p /app/data

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/api/health | grep -q '"status": "ok"' || wget -qO- http://127.0.0.1:8080/healthz | grep -q '"status":"ok"' || exit 1

CMD ["/app/scripts/entrypoint.sh"]
