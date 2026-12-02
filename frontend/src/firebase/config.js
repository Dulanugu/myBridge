import ReactGA from "react-ga";

// The emulator build talks to Firebase through the same origin: nginx routes
// /auth to the Auth emulator and /.ws + /.lp to the database emulator, so this
// works on localhost, on a LAN address and behind a tunnel alike.
const origin = window.location.origin;

export const config = {
  apiKey: "test_api_key",
  authDomain: "test_domain",
  databaseURL: `${origin}/?ns=demo-bridge`,
  projectId: "demo-bridge",
  storageBucket: "test_storage_bucket",
  messagingSenderId: "test_messaging_sender_id"
};

export const initializeReactGA = () => {
  ReactGA.initialize("test_ga_tracking");
  ReactGA.pageview("/");
};
