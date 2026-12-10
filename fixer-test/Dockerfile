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
# The Fixer model code imports cosmos_predict2 (NVIDIA Cosmos-Predict2); the base image does not ship it.
RUN git clone --depth 1 https://github.com/nvidia-cosmos/cosmos-predict2.git /opt/cosmos-predict2
ENV PYTHONPATH=/opt/cosmos-predict2:/opt/Fixer/src
# Cosmos' Qwen text encoder asserts flash_attn; Fixer never uses the text encoder, so drop the assertion instead of compiling flash-attn.
RUN sed -i 's/^\( *\)assert is_flash_attn_2_available().*/\1pass/' /opt/cosmos-predict2/imaginaire/networks/qwen2_5_vl.py && grep -n "is_flash_attn_2_available" /opt/cosmos-predict2/imaginaire/networks/qwen2_5_vl.py
# Fail the build, with the real error, if Fixer's model code cannot be imported (cheaper than finding out on a GPU worker).
RUN python -c "import pix2pix_turbo_nocond_cosmos_base_faster_tokenizer"
# Pre-compile gsplat's CUDA extension for the 24 GB cards (Ampere 8.6, Ada 8.9) so the first job does not spend 4 minutes on it.
ENV TORCH_CUDA_ARCH_LIST="8.6;8.9"
RUN python -c "import torch, gsplat.cuda._backend" || echo "gsplat precompile skipped"
COPY handler.py /opt/handler.py
WORKDIR /opt
CMD ["/opt/venv/bin/python", "-u", "/opt/handler.py"]
