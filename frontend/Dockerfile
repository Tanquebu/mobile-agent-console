FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig*.json index.html ./
COPY public ./public
COPY src ./src
COPY tests ./tests
RUN npm run test:ui
# Vite conserva i permessi dei file pubblici anche da un export Git restrittivo.
RUN npm run build && chmod -R a+rX dist

FROM nginx:1.29-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
