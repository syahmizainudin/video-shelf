// Mounts the page. Everything that runs is in these modules; ui.html holds only the styles and #app.
import { mount } from "svelte";
import App from "./App.svelte";

mount(App, { target: document.getElementById("app") });
