# ComfyUI Danbooru Anima Prompt

[Japanese](README.md) · [Original Chinese documentation](README.zh.md)

A maintained fork of [Zove-try/ComfyUI-Danbooru-Anima-Prompt](https://github.com/Zove-try/ComfyUI-Danbooru-Anima-Prompt), focused on prompt authoring for Anima and other anime models.

## Main nodes

- **Random Prompt:** context-based or independent draws of pose, expression, background, lighting, visual framing, clothing and accessories. Toggle or reroll categories separately.
- **Danbooru Browser / Gelbooru Browser:** search posts and output images and categorized tags.
- **Tag Classifier:** separates character, artist, body, clothing, pose, expression, background and other tags.
- **Prompt Combiner:** formats categorized tags for the selected model.
- **Prompt Composer / Text:** edit, concatenate and deduplicate text.

For reference-based character and style workflows, disable clothing/accessory draws as appropriate and use pose, expression, background, lighting and visual categories. Connect the resulting STRING to the existing positive conditioning path.

## Installation

Clone this fork into ComfyUI's custom_nodes directory using the original directory name. Install requirements.txt using the Python environment that runs ComfyUI and restart ComfyUI. If replacing upstream, use the existing checkout; do not load both copies.

## Security changes

The output viewer and its associated file-management APIs, ZIP restore, cloud translation/model discovery, remote fuzzy search and insecure TLS diagnostic endpoint are disabled. Local dictionaries and core prompt nodes remain available. Image fetching is restricted to named HTTPS service domains without redirects. Image proxies reject non-raster responses. Remote model code is disabled, settings API keys are masked, and settings writes use a restricted temporary file.

These changes reduce specific attack surfaces, not a guarantee of complete security. Restrict ComfyUI access to trusted users, keep secrets out of Git and cloud sync, and review changes before upgrading.

## License

GPL-3.0. Original author and third-party data attribution: [original documentation](README.zh.md). See [LICENSE](LICENSE).

## UI language

The Japanese locale localizes controls, settings and explanatory text while retaining the English node names and connection labels used in workflows and documentation. Artist Picker is displayed as Artist選択 in Japanese. Rating labels and model tags remain recognizable. Untranslated secondary strings fall back to English or their original text. Model prompts and stored widget values are unchanged.
