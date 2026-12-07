export const SAVED_HOSPITALS_KEY = "medipass_saved_hospitals_v1";

export function savedHospitalKey(hospitalId, treatmentCode) {
  return JSON.stringify([hospitalId, treatmentCode]);
}

function isCalendarDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.valueOf()) && date.toISOString().slice(0, 10) === value;
}

function isValidQuote({ amountKrw, confirmedOn, unit } = {}) {
  return Number.isSafeInteger(amountKrw) && amountKrw > 0 &&
    isCalendarDate(confirmedOn) && ["single", "bundle"].includes(unit);
}

function isValidHospital(record) {
  if (!record || ![record.hospitalId, record.treatmentCode, record.hospitalName, record.treatmentName]
    .every((field) => typeof field === "string" && field.trim())) return false;
  return typeof record.regionName === "string" &&
    Number.isSafeInteger(record.minPriceKrw) && record.minPriceKrw >= 0 &&
    Number.isSafeInteger(record.maxPriceKrw) && record.maxPriceKrw >= record.minPriceKrw;
}

export function loadSavedHospitals(storage) {
  const stored = storage.getItem(SAVED_HOSPITALS_KEY);
  if (stored === null) return [];
  let records;
  try {
    records = JSON.parse(stored);
  } catch {
    throw new Error("저장된 관심 병원 목록을 읽을 수 없습니다.");
  }
  if (!Array.isArray(records) || !records.every((record) => isValidHospital(record) &&
    record.key === savedHospitalKey(record.hospitalId, record.treatmentCode) &&
    Array.isArray(record.quotes) && record.quotes.every((quote) => quote &&
      Number.isSafeInteger(quote.id) && quote.id > 0 && isValidQuote(quote)))) {
    throw new Error("저장된 관심 병원 목록을 읽을 수 없습니다.");
  }
  return records;
}

function writeSavedHospitals(storage, records) {
  storage.setItem(SAVED_HOSPITALS_KEY, JSON.stringify(records));
  return records;
}

export function saveHospital(storage, hospital) {
  if (!isValidHospital(hospital)) throw new Error("저장할 병원과 비급여 항목을 확인해 주세요.");
  const { hospitalId, treatmentCode, hospitalName, treatmentName, regionName, minPriceKrw, maxPriceKrw } = hospital;
  const key = savedHospitalKey(hospitalId, treatmentCode);
  const records = loadSavedHospitals(storage);
  if (records.some((record) => record.key === key)) return records;
  const record = {
    key, hospitalId, treatmentCode, hospitalName, treatmentName, regionName,
    minPriceKrw, maxPriceKrw, quotes: [],
  };
  return writeSavedHospitals(storage, [record, ...records]);
}

export function removeSavedHospital(storage, key) {
  const records = loadSavedHospitals(storage);
  return writeSavedHospitals(storage, records.filter((record) => record.key !== key));
}

function changeQuotes(storage, key, update) {
  const records = loadSavedHospitals(storage);
  const index = records.findIndex((record) => record.key === key);
  if (index === -1) throw new Error("관심 병원 목록에서 이 항목을 찾을 수 없습니다.");
  const record = records[index];
  records[index] = { ...record, quotes: update(record.quotes) };
  return writeSavedHospitals(storage, records);
}

export function saveQuote(storage, key, values, quoteId = null) {
  if (!isValidQuote(values)) throw new Error("견적 금액, 확인일, 단위를 확인해 주세요.");
  const { amountKrw, confirmedOn, unit } = values;
  return changeQuotes(storage, key, (quotes) => {
    const quote = { amountKrw, confirmedOn, unit };
    if (quoteId === null) {
      const id = quotes.reduce((largest, entry) => Math.max(largest, entry.id), 0) + 1;
      return [...quotes, { id, ...quote }];
    }
    if (!quotes.some((entry) => entry.id === quoteId)) {
      throw new Error("수정할 견적을 찾을 수 없습니다.");
    }
    return quotes.map((entry) => entry.id === quoteId ? { id: quoteId, ...quote } : entry);
  });
}

export function removeQuote(storage, key, quoteId) {
  return changeQuotes(storage, key, (quotes) => quotes.filter((quote) => quote.id !== quoteId));
}
