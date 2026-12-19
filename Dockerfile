# 추출 서버 이미지. compose.yaml이 target을 골라 쓴다.
#   web         빌드한 화면 + API로 넘겨주는 nginx
#   app         API와 가짜 모델 워커(GPU 패키지 없음)
#   worker-gpu  실제 모델 워커(amd64 + NVIDIA GPU). 모델 가중치는 넣지 않고 실행할 때 연결한다

FROM node:24.24.0-alpine AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM nginx:1.30.9-alpine AS web
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /web/dist /usr/share/nginx/html

FROM python:3.12.16-slim-trixie AS python-base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore \
    MSDS_DATA_DIR=/data HF_HOME=/models
# 새로 만든 볼륨은 이 폴더의 소유자를 물려받는다
RUN useradd --uid 1000 --create-home msds && install -d -o msds -g msds /data /models
WORKDIR /app
COPY requirements.txt requirements-cpu.txt ./
RUN pip install -r requirements-cpu.txt

FROM python-base AS worker-gpu
RUN pip install torch==2.14.0 --index-url https://download.pytorch.org/whl/cu130 && pip install -r requirements.txt
COPY . .
USER msds
CMD ["python", "-m", "app.worker"]

FROM python-base AS app
COPY . .
USER msds
CMD ["python", "-m", "app.main", "serve", "--host", "0.0.0.0"]
