FROM nginx:alpine

RUN apk add --no-cache python3

WORKDIR /app

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY stitch_spatialops_flightdeck_dashboard/ /usr/share/nginx/html/
COPY backend/ /app/backend/
COPY scripts/ /app/scripts/

RUN sed -i 's/\r$//' /app/scripts/*.sh /app/scripts/*.py /app/backend/*.py && chmod +x /app/scripts/*.sh /app/scripts/*.py /app/backend/app.py && mkdir -p /app/data

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/api/health | grep -q '"status": "ok"' || wget -qO- http://127.0.0.1:8080/healthz | grep -q '"status":"ok"' || exit 1

CMD ["/app/scripts/entrypoint.sh"]
