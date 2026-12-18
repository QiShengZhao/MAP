import React from "react";
import ReactDOM from "react-dom/client";
import "./styles/marketplace.css";
import App from "./App";
import "./styles/merchant.css";
import "./styles/purchase-product.css";
import "./styles/cart.css";
import "./styles/checkout.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
