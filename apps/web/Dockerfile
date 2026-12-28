FROM node:22-alpine
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
ENV HOSTNAME=0.0.0.0
COPY apps/web/package.json /app/package.json
COPY apps/web/package-lock.json /app/package-lock.json
RUN npm ci --include=dev
COPY apps/web /app
RUN npm run build
EXPOSE 3000
ARG GIT_COMMIT=""
ENV GIT_COMMIT=$GIT_COMMIT
CMD ["sh", "-c", "npx next start -H 0.0.0.0 -p ${PORT:-3000}"]
