# Stage 0, "build-stage", based on Node.js, to build and compile the frontend
FROM node:20.19.5 AS build-stage

WORKDIR /app

COPY package*.json /app/

RUN npm install

COPY ./ /app/

# Our patched busytex engine (busytex.{js,wasm}) is committed and copied above.
# The large stock TeX Live *.data bundles are git-ignored; fetch them here so
# Vite bundles them into dist/. Skips files already present, so local builds
# (which have them on disk) are a no-op; fresh checkouts (CI/production) download
# them from the upstream busytex release.
RUN bash /app/scripts/download-tex-engine.sh

# Quarto 2's WebAssembly build, for the Quarto editor's preview, likewise
# git-ignored and fetched from its pinned release.
RUN bash /app/scripts/download-quarto-wasm.sh

ARG VITE_API_URL
ARG VITE_STRIPE_PUBLISHABLE_KEY
ARG VITE_MIXPANEL_TOKEN
ARG VITE_GH_CLIENT_ID
ARG VITE_ZENODO_CLIENT_ID
ARG VITE_GOOGLE_CLIENT_ID
ARG VITE_TEXMF_PROXY

# Vite reads VITE_* at build time; promote build args to env vars for npm build
ENV VITE_API_URL=${VITE_API_URL}
ENV VITE_STRIPE_PUBLISHABLE_KEY=${VITE_STRIPE_PUBLISHABLE_KEY}
ENV VITE_MIXPANEL_TOKEN=${VITE_MIXPANEL_TOKEN}
ENV VITE_GH_CLIENT_ID=${VITE_GH_CLIENT_ID}
ENV VITE_ZENODO_CLIENT_ID=${VITE_ZENODO_CLIENT_ID}
ENV VITE_GOOGLE_CLIENT_ID=${VITE_GOOGLE_CLIENT_ID}
ENV VITE_TEXMF_PROXY=${VITE_TEXMF_PROXY}

RUN npm run build


# The Office add-in, which is served beside the app so it shares its origin,
# from its own folder, given as the build context "office-addin"
FROM node:20.19.5 AS office-addin-stage

WORKDIR /app

COPY --from=office-addin package*.json /app/

RUN npm ci

COPY --from=office-addin . /app/

ARG HUB_URL

RUN npm run build && npm run manifest


# The Nginx config with only the add-in, so CI can check both without
# building the app
FROM nginx:1 AS office-addin-server

COPY --from=office-addin-stage /app/dist/ /usr/share/nginx/html/office/

COPY ./nginx.conf /etc/nginx/conf.d/default.conf
COPY ./nginx-backend-not-found.conf /etc/nginx/extra-conf.d/backend-not-found.conf


# Final stage, based on Nginx, to have only the compiled app, ready for production with Nginx
FROM office-addin-server

COPY --from=build-stage /app/dist/ /usr/share/nginx/html
