FROM node:22-alpine AS web-builder
WORKDIR /web
COPY apps/web/package.json ./
RUN npm install
COPY apps/web ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY services/python-engine/requirements.txt ./services/python-engine/requirements.txt
RUN pip install --no-cache-dir -r ./services/python-engine/requirements.txt

COPY services/python-engine ./services/python-engine
COPY --from=web-builder /web/dist ./apps/web/dist

ENV APP_ENV=production \
    LOCAL_WORKSPACE_ENABLED=true \
    SERVE_WEB_DIST=true \
    PORT=8000 \
    HOST=0.0.0.0

EXPOSE 8000
CMD ["python", "services/python-engine/run_prod.py"]
