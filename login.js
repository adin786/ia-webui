"use strict";
const form = document.querySelector("#login");
const message = document.querySelector("#login-message");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  message.textContent = "";
  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    location.replace("/");
  } catch (error) {
    message.textContent = error.message || "Sign-in failed.";
    button.disabled = false;
  }
});
