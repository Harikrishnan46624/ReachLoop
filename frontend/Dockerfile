# syntax=docker/dockerfile:1
# The web console: the Vite build served by nginx, which forwards /v1 to the API on the same
# origin, so the API needs no CORS settings.
#   docker build -t reachloop-web frontend
#   docker run -p 8080:80 -e REACHLOOP_API_URL=http://api:8000 reachloop-web

FROM node:24-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
ENV REACHLOOP_API_URL=http://api:8000
# The nginx image fills ${REACHLOOP_API_URL} in templates/*.template at start.
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 80
