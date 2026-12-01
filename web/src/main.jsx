import React from "react";
import { createRoot } from "react-dom/client";
import NovaApp from "./NovaApp.jsx";
import "./styles.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode><NovaApp /></React.StrictMode>,
);
