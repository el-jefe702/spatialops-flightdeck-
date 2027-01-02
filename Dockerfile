FROM debian:bookworm-20261218-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS tailwind-builder

ARG TAILWIND_VERSION=3.4.17
ARG TAILWIND_SHA256=7d24f7fa191d2193b78cd5f5a42a6093e14409521908529f42d80b11fde1f1d4

RUN apt-get update \
  && apt-get install -y --no-install-recommends curl ca-certificates \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://github.com/tailwindlabs/tailwindcss/releases/download/v${TAILWIND_VERSION}/tailwindcss-linux-x64" -o /usr/local/bin/tailwindcss \
  && echo "${TAILWIND_SHA256}  /usr/local/bin/tailwindcss" | sha256sum -c - \
  && chmod +x /usr/local/bin/tailwindcss \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY tailwind.config.js /build/tailwind.config.js
COPY styles/tailwind-input.css /build/styles/tailwind-input.css
COPY stitch_spatialops_flightdeck_dashboard/ /build/stitch_spatialops_flightdeck_dashboard/

RUN /usr/local/bin/tailwindcss \
  -c /build/tailwind.config.js \
  -i /build/styles/tailwind-input.css \
  -o /build/tailwind.min.css \
  --minify

FROM rust:1-alpine3.24@sha256:8dff9d92dbf2ec89a5f1dca2cc9f1e8fff245268023e8697a1c219c5c175f31d AS zola-builder

ARG INSTALL_ZOLA=true
ARG ZOLA_VERSION=0.23.6
ARG ZOLA_SOURCE_SHA256=193db594222cd9c1097387ce17272cbbe672c3a894c263f6f4c436a7fedb379f

RUN mkdir -p /out/bin \
  && if [ "${INSTALL_ZOLA}" = "true" ]; then \
       apk add --no-cache curl ca-certificates tar pkgconfig make g++ openssl-dev openssl-libs-static musl-dev \
       && mkdir -p /build/zola \
       && curl -fsSL --proto '=https' --tlsv1.2 --retry 5 --retry-delay 2 --retry-all-errors \
            "https://github.com/getzola/zola/archive/refs/tags/v${ZOLA_VERSION}.tar.gz" -o /tmp/zola-src.tar.gz \
       && echo "${ZOLA_SOURCE_SHA256}  /tmp/zola-src.tar.gz" | sha256sum -c - \
       && tar -xzf /tmp/zola-src.tar.gz -C /build/zola --strip-components=1 \
       && cd /build/zola \
       && TARGET="$(uname -m)-unknown-linux-musl" \
       && TARGET_ENV="$(printf '%s' "${TARGET}" | tr 'a-z-' 'A-Z_')" \
       && export "CARGO_TARGET_${TARGET_ENV}_RUSTFLAGS=-C target-feature=+crt-static" \
       && OPENSSL_STATIC=1 cargo build --release --locked --target "${TARGET}" \
       && cp "/build/zola/target/${TARGET}/release/zola" /out/bin/zola \
       && chmod +x /out/bin/zola \
       && /out/bin/zola --version \
       && rm -rf /tmp/zola-src.tar.gz /build/zola; \
     fi

FROM nginx:1.30.9-alpine3.24@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce

ARG TYPST_VERSION=0.15.1
ARG TYPST_SHA256=a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c
ARG GOOGLE_FONTS_COMMIT=d50d12f162efc7bde4ce60f64b03949c56c9f317
ARG FONT_INTER_SHA256=29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031
ARG FONT_JETBRAINSMONO_SHA256=48715a42ec242c21e9f02692891e147d022299a52e48d5e413e1a942193ffeda
ARG FONT_SPACEGROTESK_SHA256=acad6de1fc93436f5c0f1f4137751ef04f1aea3063e7036535970ffcfbd79f72
ARG FONT_UNIFRAKTURMAGUNTIA_SHA256=d64afc0547059dd2e4a78da48bda0aba0a9901be58c7f8c201a8b2b6b4492cc8
ARG FONT_UNIFRAKTURCOOK_SHA256=ea002fa9c65f1a612af100e00d87ab65f16381f450020ec3d021f3dbf79a6dcd
ARG FONT_BARLOW_REGULAR_SHA256=95aa02c7c43096e0dd44d787ba6216864a67157e402adab59b35572e0c1577ea
ARG FONT_BARLOW_BOLD_SHA256=84e6a4d61e7c3e21f3c50ea6a4f7e5303a3467864c038be6ea3759bab8d547f9
ARG FONT_LORA_REGULAR_SHA256=822a6621ccbe8d97d20ac88c1c41f5615c9c2c202eaa75f272cd452aac6475a7
ARG FONT_LORA_ITALIC_SHA256=22d8d8854b53807aa664ca34f2031a9ed57a1d0dea296b8b96cdd3aad937a2b3
ARG FONT_IBMPLEXMONO_REGULAR_SHA256=6a3412f058c7d8dfd9170c41e85ade48e5156ecb89356110ca57a0a27734af46
ARG FONT_IBMPLEXMONO_BOLD_SHA256=ac27abd6450a64dd94467580a02fe6235156d5b92f2926ebbc8e7489df64e0be
ARG FONT_FIRACODE_SHA256=9335b082b3c7850d98a64b584f3417f65355f3471278bb5eeb8c6c0e8657aeeb
ARG FONT_ROBOTOMONO_SHA256=66a80e79d17e4c7cabd162e2916578a4cc08fd19eef6e2a643305eae9c567b2b
ARG FONT_SOURCECODEPRO_SHA256=b400fc584e10aff25d0e775ce181b4fc1c5ea1b5dc37b81aeb2084375b945790

RUN apk add --no-cache python3 py3-pip curl xz ca-certificates fontconfig font-dejavu \
  && curl -fsSL --proto '=https' --tlsv1.2 --retry 5 --retry-delay 2 --retry-all-errors "https://github.com/typst/typst/releases/download/v${TYPST_VERSION}/typst-x86_64-unknown-linux-musl.tar.xz" -o /tmp/typst.tar.xz \
  && echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c - \
  && tar -xf /tmp/typst.tar.xz -C /tmp \
  && mv /tmp/typst-x86_64-unknown-linux-musl/typst /usr/local/bin/typst \
  && chmod +x /usr/local/bin/typst \
  && rm -rf /tmp/typst* \
  && mkdir -p /usr/share/fonts/truetype/flightdeck \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/inter/Inter%5Bopsz%2Cwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/Inter.ttf \
  && echo "${FONT_INTER_SHA256}  /usr/share/fonts/truetype/flightdeck/Inter.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/JetBrainsMono.ttf \
  && echo "${FONT_JETBRAINSMONO_SHA256}  /usr/share/fonts/truetype/flightdeck/JetBrainsMono.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/SpaceGrotesk.ttf \
  && echo "${FONT_SPACEGROTESK_SHA256}  /usr/share/fonts/truetype/flightdeck/SpaceGrotesk.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/unifrakturmaguntia/UnifrakturMaguntia-Book.ttf" -o /usr/share/fonts/truetype/flightdeck/UnifrakturMaguntia-Book.ttf \
  && echo "${FONT_UNIFRAKTURMAGUNTIA_SHA256}  /usr/share/fonts/truetype/flightdeck/UnifrakturMaguntia-Book.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/unifrakturcook/UnifrakturCook-Bold.ttf" -o /usr/share/fonts/truetype/flightdeck/UnifrakturCook-Bold.ttf \
  && echo "${FONT_UNIFRAKTURCOOK_SHA256}  /usr/share/fonts/truetype/flightdeck/UnifrakturCook-Bold.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/barlow/Barlow-Regular.ttf" -o /usr/share/fonts/truetype/flightdeck/Barlow-Regular.ttf \
  && echo "${FONT_BARLOW_REGULAR_SHA256}  /usr/share/fonts/truetype/flightdeck/Barlow-Regular.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/barlow/Barlow-Bold.ttf" -o /usr/share/fonts/truetype/flightdeck/Barlow-Bold.ttf \
  && echo "${FONT_BARLOW_BOLD_SHA256}  /usr/share/fonts/truetype/flightdeck/Barlow-Bold.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/lora/Lora%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/Lora.ttf \
  && echo "${FONT_LORA_REGULAR_SHA256}  /usr/share/fonts/truetype/flightdeck/Lora.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/lora/Lora-Italic%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/Lora-Italic.ttf \
  && echo "${FONT_LORA_ITALIC_SHA256}  /usr/share/fonts/truetype/flightdeck/Lora-Italic.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/ibmplexmono/IBMPlexMono-Regular.ttf" -o /usr/share/fonts/truetype/flightdeck/IBMPlexMono-Regular.ttf \
  && echo "${FONT_IBMPLEXMONO_REGULAR_SHA256}  /usr/share/fonts/truetype/flightdeck/IBMPlexMono-Regular.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/ibmplexmono/IBMPlexMono-Bold.ttf" -o /usr/share/fonts/truetype/flightdeck/IBMPlexMono-Bold.ttf \
  && echo "${FONT_IBMPLEXMONO_BOLD_SHA256}  /usr/share/fonts/truetype/flightdeck/IBMPlexMono-Bold.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/firacode/FiraCode%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/FiraCode.ttf \
  && echo "${FONT_FIRACODE_SHA256}  /usr/share/fonts/truetype/flightdeck/FiraCode.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/robotomono/RobotoMono%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/RobotoMono.ttf \
  && echo "${FONT_ROBOTOMONO_SHA256}  /usr/share/fonts/truetype/flightdeck/RobotoMono.ttf" | sha256sum -c - \
  && curl -fsSL --retry 5 --retry-delay 2 --retry-all-errors "https://raw.githubusercontent.com/google/fonts/${GOOGLE_FONTS_COMMIT}/ofl/sourcecodepro/SourceCodePro%5Bwght%5D.ttf" -o /usr/share/fonts/truetype/flightdeck/SourceCodePro.ttf \
  && echo "${FONT_SOURCECODEPRO_SHA256}  /usr/share/fonts/truetype/flightdeck/SourceCodePro.ttf" | sha256sum -c - \
  && fc-cache -f

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /app/requirements.txt

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx-security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY nginx-security-headers-html.conf /etc/nginx/snippets/security-headers-html.conf
COPY nginx-proxy-headers.conf /etc/nginx/snippets/proxy-api-headers.conf
COPY stitch_spatialops_flightdeck_dashboard/ /usr/share/nginx/html/
COPY --from=tailwind-builder /build/tailwind.min.css /usr/share/nginx/html/assets/vendor/tailwind.min.css
COPY --from=zola-builder /out/bin/ /usr/local/bin/
COPY backend/ /app/backend/
COPY cad/ /app/cad/
COPY templates/ /app/templates/
COPY stitch_spatialops_flightdeck_dashboard/assets/brand/spatialops-compass-emblem.png /app/templates/assets/brand/
COPY stitch_spatialops_flightdeck_dashboard/assets/brand/slcreations-emblem.png /app/templates/assets/brand/
COPY stitch_spatialops_flightdeck_dashboard/assets/brand/defiant-fungi-logo.png /app/templates/assets/brand/
COPY scripts/ /app/scripts/

RUN sed -i 's/\r$//' /app/scripts/*.sh /app/scripts/*.py /app/backend/*.py && chmod +x /app/scripts/*.sh /app/scripts/*.py /app/backend/app.py && mkdir -p /app/data /app/data/tenant_logos /usr/share/nginx/tenants

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/api/health | grep -q '"status": "ok"' || exit 1

STOPSIGNAL SIGTERM

CMD ["/app/scripts/entrypoint.sh"]
