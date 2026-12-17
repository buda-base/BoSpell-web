# Hosting the spell checker on Modal

`modal_app.py` runs the small byT5 model (`BDRC/Bo-Spell-Checker`, ONNX int8,
287 MB) on a CPU container (4 cores, 4 GiB RAM, no GPU) and gives it a web
address. The review tool calls that address instead of loading the model.

## Before you start

You need: an invite to BDRC's Modal workspace, and a Hugging Face token that can
read `BDRC/Bo-Spell-Checker` (read-only is enough).

## One-time setup

```bash
pip install modal
modal setup                      # opens a browser to log in; pick the BDRC workspace
```

Make a long random key for the service (the review tool will send it with every
call) and store both secrets in Modal. They never go in the code or in git:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # copy the output
modal secret create huggingface HF_TOKEN=hf_...your_token...
modal secret create tispell-api TISPELL_API_TOKEN=...the_random_key...
```

## Deploy

```bash
modal deploy modal_app.py
```

The first deploy builds the image and downloads the weights into it (a few
minutes). Modal then prints the address, like
`https://<workspace>--tispell-byt5-spellchecker-web.modal.run`.

## Check it

```bash
curl https://<that address>/health                       # no key needed
curl -X POST https://<that address>/ \
  -H "Authorization: Bearer <the_random_key>" \
  -H "Content-Type: application/json" \
  -d '{"text": "བདག་ནི་ཡུལ་འདིར་འོངས་སོ།"}'
```

A wrong or missing key must give `401`.

## Point the review tool at it

In the backend's environment (`.env` locally, or Render's environment settings):

```
TISPELL_MODAL_URL=https://<that address>/
TISPELL_MODAL_TOKEN=<the_random_key>
# and remove TISPELL_ONNX_DIR, which would make the backend load the model itself
```

## Good to know

- **Cold start:** after 5 idle minutes the container stops. The next call waits
  about half a minute while the model loads (the client allows 2 minutes). To
  keep one always warm, uncomment `min_containers=1` in `modal_app.py` (costs
  money all day).
- **Parallel annotators:** up to 3 containers run at once (`max_containers`).
- **Reproducible builds:** set `HF_REVISION` in `modal_app.py` to a commit of
  the model repo so a redeploy never picks up a changed model.
- **Updating:** run `modal deploy modal_app.py` again; the address stays the same.
- **Stopping:** `modal app stop tispell-byt5`.
- **Not yet deployed:** this was tested locally (the same service code, with the
  real model, called by the review tool's client). The Modal wrapper itself needs
  the BDRC workspace; if `modal deploy` complains about a decorator argument, the
  names to check are `scaledown_window`, `max_containers` and `asgi_app`.
