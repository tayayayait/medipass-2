import assert from "node:assert/strict";
import test from "node:test";

import {
  SAVED_HOSPITALS_KEY,
  loadSavedHospitals,
  removeQuote,
  removeSavedHospital,
  saveHospital,
  saveQuote,
} from "../../src/medipass/static/saved-hospitals.mjs";

const hospital = {
  hospitalId: "hospital-a",
  treatmentCode: "HE1110000",
  hospitalName: "분당A병원",
  treatmentName: "허리 MRI",
  regionName: "성남분당구",
  minPriceKrw: 280_000,
  maxPriceKrw: 320_000,
};
const firstQuote = { amountKrw: 315_000, confirmedOn: "2026-12-06", unit: "single" };

function memoryStorage() {
  const values = new Map();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
}

test("saving the same hospital and item twice keeps one record and its quotes", () => {
  const storage = memoryStorage();
  const [saved] = saveHospital(storage, hospital);
  saveQuote(storage, saved.key, firstQuote);
  saveHospital(storage, hospital);

  const records = loadSavedHospitals(storage);
  assert.equal(records.length, 1);
  assert.equal(records[0].hospitalName, hospital.hospitalName);
  assert.equal(records[0].quotes[0].amountKrw, firstQuote.amountKrw);
});

test("items for the same hospital have distinct records and quote histories", () => {
  const storage = memoryStorage();
  const [first] = saveHospital(storage, hospital);
  saveHospital(storage, {
    ...hospital,
    treatmentCode: "MX1220000",
    treatmentName: "도수치료",
  });
  saveQuote(storage, first.key, firstQuote);

  const records = loadSavedHospitals(storage);
  assert.equal(records.length, 2);
  assert.equal(records.find((record) => record.key === first.key).quotes.length, 1);
  assert.equal(records.find((record) => record.treatmentCode === "MX1220000").quotes.length, 0);
});

test("quote revisions preserve their IDs and deleting a quote retains the hospital", () => {
  const storage = memoryStorage();
  const [saved] = saveHospital(storage, hospital);
  const [withQuote] = saveQuote(storage, saved.key, firstQuote);
  const [quote] = withQuote.quotes;
  const replacement = { amountKrw: 680_000, confirmedOn: "2026-12-08", unit: "bundle" };
  saveQuote(storage, saved.key, replacement, quote.id);
  saveQuote(storage, saved.key, firstQuote);

  const [reopened] = loadSavedHospitals(storage);
  assert.equal(reopened.quotes.length, 2);
  assert.deepEqual(reopened.quotes.find(({ id }) => id === quote.id), { id: quote.id, ...replacement });

  removeQuote(storage, saved.key, quote.id);
  const [retained] = loadSavedHospitals(storage);
  assert.equal(retained.hospitalId, hospital.hospitalId);
  assert.equal(retained.quotes.length, 1);
  assert.equal(retained.quotes[0].amountKrw, firstQuote.amountKrw);
});

test("invalid or missing quote inputs leave existing records intact", () => {
  const storage = memoryStorage();
  const [saved] = saveHospital(storage, hospital);
  saveQuote(storage, saved.key, firstQuote);
  const original = loadSavedHospitals(storage);
  for (const quote of [
    { ...firstQuote, amountKrw: 0 },
    { ...firstQuote, amountKrw: 10.5 },
    { ...firstQuote, confirmedOn: "2026-02-31" },
    { ...firstQuote, unit: "" },
  ]) {
    assert.throws(() => saveQuote(storage, saved.key, quote));
  }
  assert.throws(() => saveQuote(storage, "missing", firstQuote));
  assert.deepEqual(loadSavedHospitals(storage), original);
});

test("removing a saved item keeps other items and their quotes", () => {
  const storage = memoryStorage();
  const [saved] = saveHospital(storage, hospital);
  const otherHospital = { ...hospital, hospitalId: "hospital-b" };
  const other = saveHospital(storage, otherHospital).find((record) => record.hospitalId === "hospital-b");
  saveQuote(storage, other.key, firstQuote);
  removeSavedHospital(storage, saved.key);

  const [retained] = loadSavedHospitals(storage);
  assert.equal(loadSavedHospitals(storage).length, 1);
  assert.equal(retained.hospitalId, otherHospital.hospitalId);
  assert.equal(retained.quotes.length, 1);
});

test("a failed write or unreadable saved data does not erase the prior value", () => {
  const storage = memoryStorage();
  const [saved] = saveHospital(storage, hospital);
  const original = storage.getItem(SAVED_HOSPITALS_KEY);
  const blocked = {
    ...storage,
    setItem: () => { throw new Error("storage full"); },
  };
  assert.throws(() => saveQuote(blocked, saved.key, firstQuote), /storage full/);
  assert.equal(storage.getItem(SAVED_HOSPITALS_KEY), original);

  storage.setItem(SAVED_HOSPITALS_KEY, "incomplete JSON");
  assert.throws(() => saveHospital(storage, hospital));
  assert.equal(storage.getItem(SAVED_HOSPITALS_KEY), "incomplete JSON");
});
