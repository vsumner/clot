const net = require("node:net");
const refused = err => {
  if (err.code !== "EPERM" && err.code !== "EACCES") throw err;
  console.log("loopback connection denied", err.code);
};
const socket = net.connect({ host: "127.0.0.1", port: 48737 });
socket.on("error", refused);
socket.on("connect", () => process.exit(1));
