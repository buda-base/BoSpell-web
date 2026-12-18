"""Host the small byT5 spell-checker on Modal.

The model: ``BDRC/Bo-Spell-Checker`` (private on Hugging Face), the ``onnx-int8``
folder (~287 MB). CPU only, no GPU. All the real logic is in
``tispell/wylie_onnx.py`` (the model) and ``tispell/model_service.py`` (the web
endpoint); this file only says how to build the container and run it on Modal.

One-time setup (see MODAL.md for the full steps)::

    pip install modal && modal setup
    modal secret create huggingface HF_TOKEN=hf_xxx
    modal secret create tispell-api TISPELL_API_TOKEN=<a long random string>

Deploy::

    modal deploy modal_app.py

Modal prints the endpoint URL. The review tool then needs::

    TISPELL_MODAL_URL=<that URL>
    TISPELL_MODAL_TOKEN=<the same long random string>

NOTE: written against the Modal 1.x API but not yet deployed (it needs the
BDRC workspace). If ``modal deploy`` rejects a decorator argument, the names to
check are ``scaledown_window``, ``max_containers`` and ``asgi_app``.
"""
import os

import modal

APP_NAME = "tispell-byt5"
HF_REPO = "BDRC/Bo-Spell-Checker"
# Pin to a commit of the model repo for a reproducible build; None = latest.
HF_REVISION = None
MODEL_DIR = "/model"          # where the weights are baked into the image
ONNX_DIR = MODEL_DIR + "/onnx-int8"


def download_weights() -> None:
    """Runs once at image build time, so cold starts never download 287 MB."""
    from huggingface_hub import snapshot_download

    snapshot_download(
        repo_id=HF_REPO,
        revision=HF_REVISION,
        allow_patterns=["onnx-int8/*"],
        local_dir=MODEL_DIR,
        token=os.environ["HF_TOKEN"],
    )


CPU_CORES = 4  # the model runs with exactly this many threads (see TISPELL_ONNX_THREADS)

# Same versions as the local environment the model was tested in.
image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "torch>=2.4,<3",                      # CPU build, much smaller than the CUDA wheel
        extra_index_url="https://download.pytorch.org/whl/cpu",
    )
    .pip_install(
        "transformers==4.48.3",
        "optimum[onnxruntime]==2.1.0",
        "onnxruntime==1.23.2",
        "pyewts==1.0.0",
        "numpy<3",
        "huggingface_hub>=0.30",
        "fastapi>=0.110",
    )
    .run_function(download_weights, secrets=[modal.Secret.from_name("huggingface")])
    .env({"TISPELL_ONNX_DIR": ONNX_DIR, "TISPELL_ONNX_THREADS": str(CPU_CORES)})
    .add_local_python_source("tispell")       # the tispell/ package from this repo
)

app = modal.App(APP_NAME, image=image)


@app.cls(
    cpu=CPU_CORES,                            # 4 cores
    memory=4096,                              # 4 GiB
    secrets=[modal.Secret.from_name("tispell-api")],
    scaledown_window=300,                     # stay warm 5 min after the last call
    max_containers=3,                         # up to 3 annotators' calls in parallel
    # min_containers=1,                       # uncomment to avoid cold starts (costs money)
)
class SpellChecker:
    @modal.enter()
    def load(self) -> None:
        from tispell.wylie_onnx import WylieOnnxCorrector

        self.corrector = WylieOnnxCorrector(ONNX_DIR)
        self.corrector.warmup()               # load the model before the first request

    @modal.asgi_app()
    def web(self):
        from tispell.model_service import create_service

        return create_service(self.corrector, os.environ.get("TISPELL_API_TOKEN", ""))
