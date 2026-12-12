import Dashboard from "./Dashboard";
import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {new URLSearchParams(location.search).has("dashboard") ? <Dashboard /> : <App />}
  </React.StrictMode>
);
