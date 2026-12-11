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
# Fixer's own recipe (Dockerfile.cosmos in nv-tlabs/Fixer): cosmos-predict2 1.0.9 from PyPI without deps, then requirements.txt + torchmetrics.
ENV PYTHONPATH=/opt/Fixer/src
RUN PIP_CONSTRAINT= /opt/venv/bin/pip install --no-cache-dir --no-deps "cosmos-predict2==1.0.9" \
 && PIP_CONSTRAINT= /opt/venv/bin/pip install --no-cache-dir -r /opt/Fixer/requirements.txt \
 && PIP_CONSTRAINT= /opt/venv/bin/pip install --no-cache-dir "torchmetrics[image]"
# If the Cosmos text encoder still asserts flash_attn (Fixer never uses it), drop that assertion.
RUN F=$(find /opt/venv /usr/local/lib -path "*imaginaire/networks/qwen2_5_vl.py" 2>/dev/null | head -1); \
    if [ -n "$F" ]; then sed -i 's/^\( *\)assert is_flash_attn_2_available().*/\1pass/' "$F"; echo "patched $F"; fi
# Fail the build, with the real error, if Fixer's model code cannot be imported (cheaper than finding out on a GPU worker).
RUN python -c "import natsort, lpips, transformer_engine, pix2pix_turbo_nocond_cosmos_base_faster_tokenizer"
# Pre-compile gsplat's CUDA extension for the 24 GB cards (Ampere 8.6, Ada 8.9) so the first job does not spend 4 minutes on it.
ENV TORCH_CUDA_ARCH_LIST="8.6;8.9"
RUN python -c "import torch, gsplat.cuda._backend" || echo "gsplat precompile skipped"
COPY handler.py /opt/handler.py
WORKDIR /opt
CMD ["/opt/venv/bin/python", "-u", "/opt/handler.py"]
