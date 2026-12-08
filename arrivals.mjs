const mod = await import("ttc-api");
const ttc = mod.ttc || (mod.default && mod.default.ttc) || mod.default;
const stopId = process.argv[2];

try {
  const arrivals = await ttc.arrivalTimes({ stopId });
  console.log(JSON.stringify(arrivals));
} catch (e) {
  console.error("ERROR: " + e.message);
  process.exit(1);
}
