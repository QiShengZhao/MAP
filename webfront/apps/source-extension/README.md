# MAP Supplier Agent Extension

Manifest V3 browser extension for collecting supplier product pages from 1688,
Alibaba and other supplier websites.

## Install locally

1. Open `chrome://extensions`.
2. Enable Developer mode.
3. Choose **Load unpacked** and select this directory.
4. Open a supplier product page, click the extension, configure the ERP API and token.

The extension only submits a structured snapshot to
`POST /v1/erp/agent/source-import`. It does not publish directly to the Shop.
The ERP Agent creates a draft and requires approval before publishing.

For production, configure CORS and restrict `host_permissions` to the approved
ERP origin instead of using the broad development permissions in `manifest.json`.
