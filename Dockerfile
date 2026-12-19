FROM nginx:alpine

RUN apk add --no-cache python3 curl xz ca-certificates \
  && curl -kfsSL https://github.com/typst/typst/releases/latest/download/typst-x86_64-unknown-linux-musl.tar.xz -o /tmp/typst.tar.xz \
  && tar -xf /tmp/typst.tar.xz -C /tmp \
  && mv /tmp/typst-x86_64-unknown-linux-musl/typst /usr/local/bin/typst \
  && chmod +x /usr/local/bin/typst \
  && rm -rf /tmp/typst*

WORKDIR /app

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY stitch_spatialops_flightdeck_dashboard/ /usr/share/nginx/html/
COPY backend/ /app/backend/
COPY templates/ /app/templates/
COPY scripts/ /app/scripts/

RUN sed -i 's/\r$//' /app/scripts/*.sh /app/scripts/*.py /app/backend/*.py && chmod +x /app/scripts/*.sh /app/scripts/*.py /app/backend/app.py && mkdir -p /app/data

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/api/health | grep -q '"status": "ok"' || wget -qO- http://127.0.0.1:8080/healthz | grep -q '"status":"ok"' || exit 1

CMD ["/app/scripts/entrypoint.sh"]
