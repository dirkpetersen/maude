# Codex with AWS Bedrock and Azure Foundry

Codex can use AWS Bedrock and Azure Foundry as providers in Maude. Maude uses the credentials that Claude Code already uses. You do not enter a new key.

**Status: checked against the documents only. Nobody has run this with a real Bedrock or Azure account.** The tests check the command line and the environment that Maude builds. They do not call the cloud.

## What Codex supports

### AWS Bedrock

- Codex has built-in providers for Bedrock: `amazon-bedrock-runtime` (`https://bedrock-runtime.<region>.amazonaws.com/openai/v1`, recommended) and `amazon-bedrock` (`https://bedrock-mantle.<region>.api.aws/openai/v1`). Both use the Responses API. Source: [Codex with Amazon Bedrock](https://learn.chatgpt.com/docs/amazon-bedrock) (formerly developers.openai.com/codex/amazon-bedrock).
- Credentials, in this order: a Bedrock API key (`AWS_BEARER_TOKEN_BEDROCK`, needs a region), then the AWS SDK credential chain (access keys, `AWS_PROFILE`, SSO). So SigV4 with a profile works. The same page says this. The AWS page says the OpenAI SDK needs a Bedrock API key and plain HTTP requests can use AWS credentials: [Bedrock Responses API](https://docs.aws.amazon.com/bedrock/latest/userguide/bedrock-mantle.html). Codex does the signing itself, so a profile is enough.
- The profile and the region can be set in the provider table: `[model_providers.amazon-bedrock.aws]` with `region` (and `profile`). Maude sets them with `-c` on the command line.
- Models on `bedrock-runtime` are inference profile ids, for example `global.openai.gpt-6-sol` (Codex page) or `global.openai.gpt-5.6-sol` (AWS page). The two pages name the models differently. Maude lists both. GPT OSS models do not have the Responses API on `bedrock-runtime`, so Maude does not list them. Add other ids in `~/.maude/models.json` if you need them.
- Ids of the provider names `openai`, `ollama`, `lmstudio`, `amazon-bedrock`, `amazon-bedrock-runtime` and `gcp` are reserved. Source: [Codex advanced configuration](https://learn.chatgpt.com/docs/config-file/config-advanced).

### Azure Foundry

- Codex has no built-in Azure provider. The docs show a custom `[model_providers.azure]`: `base_url`, `env_key`, `query_params`, `wire_api = "responses"`. Same source as above.
- The v1 API of Azure needs no `api-version`. The base URL is `https://<resource>.openai.azure.com/openai/v1/` or `https://<resource>.services.ai.azure.com/openai/v1/`. The model field is the deployment name. Sources: [Azure OpenAI v1 API](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/api-version-lifecycle), [Foundry Models endpoints](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/endpoints).
- One Foundry resource key works for the deployments of the resource. So the key that Claude Code uses (`ANTHROPIC_FOUNDRY_API_KEY`) should work for OpenAI deployments of the same resource, when the resource has such a deployment. The Azure pages show the key as an `api-key` header in one place and as a Bearer token in another. Maude sends both.
- Entra ID tokens work for Azure but not in this Maude feature. Maude only has the key.

## What Maude does

- **Bedrock**: Codex starts with `-c model_provider="amazon-bedrock-runtime"` and `-c model_providers.amazon-bedrock-runtime.aws.profile="bedrock"` and `...aws.region="<region>"`. The profile is the `bedrock` profile of `~/.aws` that Settings > Keys/Auth > AWS Bedrock writes. The region comes from `AWS_REGION` in the clauderc (default `us-west-2`). On Windows and macOS, where the keys live only in `~/.maude/clauderc`, Maude passes those `AWS_*` values in the environment of the launch. No key is in the command line.
- **Foundry**: Codex starts with a provider `maude-foundry` and `base_url` = the Foundry URL of the clauderc with `/anthropic` replaced by `/openai/v1`, `wire_api = "responses"`, `env_key = "AZURE_OPENAI_API_KEY"` and `env_http_headers = { api-key = "AZURE_OPENAI_API_KEY" }`. The key goes into the environment of the launch only. If the URL has another path, Maude refuses to start and opens Settings.
- All other platform keys are removed from the environment, as for every provider.
- Nothing is written to disk. Maude writes no Codex config file. All settings are `-c` overrides, and they hold no secret.
- Models: the first entry of the list is used when the model is `auto`. On Foundry, with Settings > Keys/Auth > Azure Foundry > "If a model is not available, try older versions" on (default), Maude first asks your resource which of `gpt-6.3-astra`, `gpt-6.2-astra`, `gpt-6-astra` is deployed (`POST .../openai/v1/responses`, 16 output tokens, result kept 7 days in `~/.maude/foundry-models.json`) and uses the newest one. See the Foundry section of the TUI page. Otherwise (Codex's own default model is not served there). For Foundry the list holds the OpenAI model names as deployment names. If your deployments have other names, add them in `~/.maude/models.json` (`"extra"`).
- Bedrock and Foundry are Work only by default. Codex is ticked for Home and Work by default. With Bedrock and Model auto, Codex uses `global.openai.gpt-6.3-astra`. Tick more in Settings > Work/Home if you want.

## Not verified

- No live call to Bedrock or Azure was made.
- The `-c` keys `model_providers.amazon-bedrock-runtime.aws.profile` and `.aws.region` follow the table shape in the docs. The built-in provider may ignore the region key in some Codex versions. The environment `AWS_REGION` is set too.
- The Codex docs say the Azure example in `config-advanced` uses `base_url` ending in `/openai` with `query_params`. Maude uses the newer v1 URL (`/openai/v1`) instead, without `api-version`.
- The Foundry URL of an APIM gateway may not serve `/openai/v1`. Then Codex gets an HTTP error from the gateway.
- The model ids on Bedrock differ between the Codex page (`gpt-6-*`) and the AWS page (`gpt-5.6-sol`). They may change; check the model card of your region.
- The reviewer config of `lib/codex.sh` used `.../openai` (no `/v1`) with `wire_api = "responses"` and no `api-version`. The legacy route needs `api-version`, only `/openai/v1` does not. It now appends `/v1`.
