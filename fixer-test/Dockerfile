# Fixer 2 test worker (NVIDIA Fixer, Open Model License). Separate from the Intus worker: it only renders views from a
# published tour and cleans them with Fixer, to see whether Fixer is worth building into the pipeline.
#   Built by .github/workflows/fixer-test-image.yml -> ghcr.io/olisil/fixer-test:latest
# Base: the environment NVIDIA's Fixer repository is written for.
FROM nvcr.io/nvidia/cosmos/cosmos-predict2-container:1.2
ENV DEBIAN_FRONTEND=noninteractive PIP_BREAK_SYSTEM_PACKAGES=1
RUN apt-get update && apt-get install -y --no-install-recommends curl git ca-certificates && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y --no-install-recommends nodejs && rm -rf /var/lib/apt/lists/* \
    && npm install -g @playcanvas/splat-transform@3.10.3
# A venv on top of the base's packages: the base pins some libraries (httpcore...) that runpod would otherwise clash with.
RUN python3 -m venv --system-site-packages /opt/venv && PIP_CONSTRAINT= /opt/venv/bin/pip install --no-cache-dir runpod requests pillow "huggingface_hub[cli]" gsplat
ENV PATH=/opt/venv/bin:$PATH
RUN git clone --depth 1 https://github.com/nv-tlabs/Fixer.git /opt/Fixer
COPY handler.py /opt/handler.py
WORKDIR /opt
CMD ["/opt/venv/bin/python", "-u", "/opt/handler.py"]
