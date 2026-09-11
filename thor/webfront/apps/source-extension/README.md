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

The manifest grants static content access only to 1688 and Alibaba. Access to a
configured ERP origin is requested at runtime for that exact origin, and the
Bearer token is stored in `chrome.storage.session` rather than durable local
storage. Production ERP origins must use HTTPS; HTTP is accepted only for a
local development origin.
