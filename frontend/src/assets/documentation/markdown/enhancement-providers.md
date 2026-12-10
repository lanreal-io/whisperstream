# Local, Ollama, and cloud enhancement providers

Whisperstream 2.0.0.

## Choose where cleanup runs

AI Enhancement optionally cleans a completed dictation before Whisperstream inserts it. Choose **Local** to run cleanup on this computer, or configure Ollama, Gemini, OpenAI, Anthropic, or a Custom service. Enhancement is off by default.

| Provider | Where cleanup runs | What you configure |
| --- | --- | --- |
| Local | On this computer | Stream-1 Mini (default), Stream-1, or Customizable (Gemma 4 E2B), each with its own speed check |
| Ollama | Where the selected Ollama model runs: this computer, another computer, or Ollama Cloud | **Endpoint** and exact **Model** name |
| Gemini | Google Gemini | **API key** and **Model** |
| OpenAI | OpenAI | **ChatGPT plan** sign-in or **API key**, and **Model** |
| Anthropic | Anthropic | **API key** and **Model** |
| Custom | The OpenAI-compatible service at your **Base URL** | **Base URL**, **Model**, and **API key** |

## Enable AI Enhancement

1. Open **Enhancement**.
2. Select a **Provider**.
3. Review any provider notices that appear. Continue only if you want to use that provider.
4. Complete the fields or guided Local setup shown for the provider.
5. Turn on **AI Enhancement** if it is still off.

For a configured service, wait for the status to show **Connected**. Local setup is complete when its download and speed check finish successfully. If setup fails, expand the connection card and follow the message shown.

The provider controls where cleanup runs. To choose how text is rewritten, see [Profiles and routing](enhancement-profiles-routing.md).

## When Whisperstream asks again

Whisperstream asks for your permission before it first sends text to Ollama, a cloud provider, or a Custom service. Local cleanup does not ask. What your permission covers depends on the provider:

- **Gemini, OpenAI, and Anthropic:** permission covers any model from that provider. Choosing another model does not ask again, and switching back to a provider you already allowed does not ask again either.
- **OpenAI with a ChatGPT plan or an API key:** each connection method needs its own permission, so switching between them asks again.
- **Ollama and Custom:** permission covers the endpoint and model shown in the notice. Changing either asks again.

Switching to a provider you have not allowed yet asks first.

## Choose a cloud model

For Gemini, OpenAI, or Anthropic, open **Model** to choose from a curated list. The **Recommended** label identifies a suggested starting point for that provider.

Whisperstream uses the list bundled with the app and makes no model-list requests. A new release can update the list without changing your saved model IDs or selections. OpenAI with a ChatGPT plan is the exception: the list shows the models your plan offers, and a saved model the plan does not offer changes to the plan's recommended model.

To use a model that is not listed, choose **Add custom model** and enter its exact model ID. Your provider account must have access to that model.

Cloud providers still need an internet connection and their own account or API access. The bundled model list does not make cloud cleanup available offline.

## If cleanup times out or fails

Whisperstream delivers Original text if a provider times out or returns an error. In a long dictation, affected parts use Original while successful parts remain enhanced.

The HUD then briefly names the provider and shows **timed out** or **returned an error**.

## Adjust Thinking and output safeguards

Open **Enhancement** and expand **Advanced**. These settings apply to the provider and model you selected.

**Thinking** lets a supported model spend extra time before answering. **Off** is the default where the model allows it. Models that require thinking start at their lowest supported setting. When the control is unavailable, the provider's default applies, or the model keeps its fixed settings. Your choice is remembered for that model and connection across all profiles. Higher levels may take longer, and changing Thinking does not extend **Enhancement timeout**. Whisperstream inserts only the model's final text, without its reasoning.

**Output safeguards** is on by default. For Local, it repairs clear digit errors and uses the original transcript when the output fails its checks. For other providers, it uses the original transcript if the model refuses, repeats itself in a loop, or returns a runaway response. Turn it off to use the model's response without these checks. Empty responses and failed requests still fall back to the original transcript. Safeguards are basic checks: they cannot catch every word a model changes or adds.

## Set up Local enhancement

Choose **Local** when cleanup must remain on this computer. Local cleanup does not need an API key and works the same way on Windows and Mac. Choose a model in the model picker:

- **Stream-1 Mini** (default): fast cleanup for English Chat and Email, with built-in prompts.
- **Stream-1**: more accurate cleanup for English Chat and Email, with the same built-in prompts. It is a larger download and needs more memory than Stream-1 Mini.
- **Customizable** (Gemma 4 E2B): lets you write your own prompts. It automatically uses the verified official Google Gemma backup if its primary download source is unavailable. A manually restored, verified Google Gemma artifact is also supported. The two Gemma artifacts may produce different results; the speed check measures the one in use.

Code profiles produce original text with Stream-1 Mini and Stream-1.

1. Select **Local** under **Provider**.
2. Keep Stream-1 Mini, or choose another model in the model picker. While AI Enhancement is off, the picker only records your choice.
3. When the speed check appears, choose **Start speed check**. Whisperstream reuses model files you already have and downloads missing ones first.
4. Follow the result shown to finish setup.
5. Turn on **AI Enhancement** if it is still off.

### Read the speed check result

Each model needs its own speed check. If you choose Stream-1 or Customizable, Whisperstream also prepares Stream-1 Mini as a fallback, downloading it if needed, and checks it only when your chosen model runs slowly. The result card then shows both results and lets you choose, for example **Use Stream-1 Mini**, **Use Stream-1 anyway**, or **Keep enhancement off**. Whisperstream does not switch models on its own. A model that is too slow on this computer cannot be selected. Downloads the outcome leaves unused are removed.

### Switch local models

With AI Enhancement on, choosing a model that has passed its speed check takes effect right away; you do not need to turn enhancement off and on. A model that has not been checked runs its speed check first.

If a model cannot be downloaded, see [Install and recover models offline](model-recovery.md) for exact files, manual installation, and single-model setup.

## Set up Gemini

Gemini is the recommended quick setup for a bring-your-own-key cloud provider.

1. Open Google's [Gemini API key guide](https://ai.google.dev/gemini-api/docs/api-key) and sign in to Google AI Studio.
2. Create or select a Google Cloud project if prompted.
3. Create an API key and copy it. Follow Google's current restriction guidance on the same page.
4. In Whisperstream, select **Gemini** and paste the key into **API key**.
5. Keep the recommended **Model** or choose another available to your key, then complete the standard enablement steps above.

Google may offer a free tier for eligible accounts and models. Regional availability, limits, data terms, and pricing can change, so check the current [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing).

## Configure another provider

### Ollama

Follow the official [Ollama quickstart](https://docs.ollama.com/quickstart), then enter the server address in **Endpoint** and the exact model name in **Model**. Ollama supports [local and cloud models](https://docs.ollama.com/cloud), so confirm where the selected model runs before enabling enhancement.

### OpenAI

Under **Connect with**, choose **ChatGPT plan** to use your ChatGPT Plus or Pro plan, or **API key** to use an OpenAI API key. New OpenAI setups without a saved key start on ChatGPT plan.

To use your ChatGPT plan:

1. Select **OpenAI** under **Provider** and review the privacy notice.
2. Choose **Continue with ChatGPT** and finish signing in on the page that opens in your browser. If you closed it, choose **Open sign-in page again**.
3. Keep the recommended **Model** or choose another one your plan offers, then complete the standard enablement steps above.

Once you are signed in, **Connection** shows **Using ChatGPT plan** in place of the API key. Cleanup counts toward your plan's usage, and your ChatGPT account's terms and data controls apply. Choose **Manage usage** to review usage in your ChatGPT settings. The same sign-in also serves meeting notes, so you do not need to sign in twice.

If something needs attention, dictation is typed without cleanup until you fix it:

- **Sign in again:** your sign-in expired. Choose **Continue with ChatGPT**.
- **Usage limit reached:** choose **Manage usage** to review your plan or this app's limit.
- **This ChatGPT plan can't be used here:** sign-in works with ChatGPT Plus or Pro. Choose **Use an API key** to connect with a key instead.
- **Model not on your plan:** choose another model.

To stop using your plan, choose **Sign out** in **Connection**, then confirm. This removes the saved sign-in from this device. If enhancement was using your plan, signing out turns AI Enhancement off. ChatGPT sign-in is unavailable while [Lockdown Mode](lockdown-mode.md) is on.

To use an API key instead, create one with the official [OpenAI API quickstart](https://developers.openai.com/api/docs/quickstart), paste it into **API key**, and choose a **Model**. OpenAI's API terms and billing apply.

### Anthropic

Create a provider key on the [Anthropic API keys](https://platform.claude.com/settings/keys) page, paste it into **API key**, and choose a **Model**. Provider terms and billing apply.

The the **Workspace ID** field appears only after a connection check reports a workspace problem. Copy the value from Anthropic Console and try again, or use a workspace-scoped API key that does not need this field. The field stays editable while you remain on the page with the same provider and key. Replacing or removing the Anthropic key also clears the saved workspace.

### Custom

Select **Custom** for a service that accepts OpenAI-compatible requests. Enter its **Base URL**, exact **Model** identifier, and **API key**, then enable enhancement. Obtain those values from the service's documentation.
