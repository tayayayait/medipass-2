/**
 * 1~4세대 실손의료보험 자기부담금 · 4세대 할증 손익분기 결정론적 엔진 (브라우저/Node 공용).
 *
 * Python `src/medipass/core/silson_engine.py` 및 `data/silson_rules_v1.json`과 1원 단위 일치합니다.
 */

export const GENERATIONS = {
  1: {
    label: "1세대 (구 실손, ~2009.09)",
    outpatientCopayRate: 0.0,
    outpatientMinDeductible: 5_000,
    inpatientCopayRate: 0.0,
    hasSurcharge: false,
  },
  2: {
    label: "2세대 (표준화 실손, 2009.10~2017.03)",
    outpatientCopayRate: 0.2,
    outpatientMinDeductible: 10_000,
    inpatientCopayRate: 0.2,
    hasSurcharge: false,
  },
  3: {
    label: "3세대 (착한 실손, 2017.04~2021.06)",
    outpatientCopayRate: 0.3,
    outpatientMinDeductible: 20_000,
    inpatientCopayRate: 0.3,
    hasSurcharge: false,
  },
  4: {
    label: "4세대 실손 (2021.07~현행)",
    outpatientCopayRate: 0.3,
    outpatientMinDeductible: 30_000,
    inpatientCopayRate: 0.3,
    hasSurcharge: true,
  },
};

export const GEN4_TIERS = [
  { tier: 1, name: "1등급 (할인)", min: 0, max: 0, rateDeltaPct: -5 },
  { tier: 2, name: "2등급 (유지)", min: 1, max: 999_999, rateDeltaPct: 0 },
  { tier: 3, name: "3등급 (+100% 할증)", min: 1_000_000, max: 1_499_999, rateDeltaPct: 100 },
  { tier: 4, name: "4등급 (+200% 할증)", min: 1_500_000, max: 2_999_999, rateDeltaPct: 200 },
  { tier: 5, name: "5등급 (+300% 할증)", min: 3_000_000, max: null, rateDeltaPct: 300 },
];

function roundHalfUp(value) {
  return Math.floor(value + 0.5);
}

export function resolveGen4Tier(cumulativePayoutKrw, annualBasePremiumKrw) {
  const cum = Math.max(0, Math.round(cumulativePayoutKrw));
  for (const t of GEN4_TIERS) {
    if (cum >= t.min && (t.max === null || cum <= t.max)) {
      const adjustedAnnual = roundHalfUp((annualBasePremiumKrw * (100 + t.rateDeltaPct)) / 100);
      return {
        tier: t.tier,
        name: t.name,
        rateDeltaPct: t.rateDeltaPct,
        annualPremiumKrw: adjustedAnnual,
      };
    }
  }
  throw new Error(`Invalid cumulative payout: ${cumulativePayoutKrw}`);
}

export function simulateSilson({
  generation = 4,
  visitType = "outpatient",
  treatmentCostKrw = 450_000,
  sessionCount = 1,
  monthlyNonpaymentPremiumKrw = 30_000,
  ytdNonpaymentPayoutKrw = 850_000,
  isExemptSpecialCase = false,
} = {}) {
  const gen = GENERATIONS[generation] || GENERATIONS[4];
  const perCost = Math.max(0, Math.round(treatmentCostKrw));
  const sessions = Math.max(1, Math.min(50, Math.round(sessionCount)));
  const monthly = Math.max(0, Math.round(monthlyNonpaymentPremiumKrw));
  const ytdBefore = Math.max(0, Math.round(ytdNonpaymentPayoutKrw));

  const rawCopay =
    visitType === "inpatient"
      ? perCost * gen.inpatientCopayRate
      : Math.max(gen.outpatientMinDeductible, perCost * gen.outpatientCopayRate);
  const perCopay = Math.min(perCost, roundHalfUp(rawCopay));
  const perPayout = Math.max(0, perCost - perCopay);

  const totalCost = perCost * sessions;
  const totalCopay = perCopay * sessions;
  const expectedPayout = perPayout * sessions;
  const ytdAfter = ytdBefore + expectedPayout;

  let tierBefore = null;
  let tierAfter = null;
  let extraPremium = 0;
  let netBenefit = expectedPayout;
  let remainingHeadroom = null;
  let decision = "CLAIM_RECOMMENDED";
  let splitStrategy = null;

  if (expectedPayout === 0) {
    decision = "NO_PAYOUT_BELOW_DEDUCTIBLE";
    netBenefit = 0;
  } else if (gen.hasSurcharge) {
    const annualBase = monthly * 12;
    tierBefore = resolveGen4Tier(ytdBefore, annualBase);
    tierAfter = resolveGen4Tier(ytdAfter, annualBase);
    remainingHeadroom = Math.max(0, 999_999 - ytdBefore);

    if (isExemptSpecialCase) {
      decision = "EXEMPT_CLAIM";
      extraPremium = 0;
      netBenefit = expectedPayout;
    } else {
      extraPremium = tierAfter.annualPremiumKrw - tierBefore.annualPremiumKrw;
      netBenefit = expectedPayout - extraPremium;
      decision = netBenefit > 0 ? "CLAIM_RECOMMENDED" : "SKIP_CLAIM";

      if (sessions >= 2 && perPayout > 0) {
        let bestK = 0;
        let bestPayout = 0;
        let bestExtra = 0;
        let bestNet = 0;
        for (let k = 0; k <= sessions; k += 1) {
          const pk = perPayout * k;
          const tk = resolveGen4Tier(ytdBefore + pk, annualBase);
          const ek = tk.annualPremiumKrw - tierBefore.annualPremiumKrw;
          const nk = pk - ek;
          if (nk > bestNet || (nk === bestNet && k < bestK)) {
            bestK = k;
            bestPayout = pk;
            bestExtra = ek;
            bestNet = nk;
          }
        }
        splitStrategy = {
          recommendedClaimSessions: bestK,
          selfPaySessions: sessions - bestK,
          optimalPayoutKrw: bestPayout,
          optimalExtraPremiumKrw: bestExtra,
          optimalNetBenefitKrw: bestNet,
          gainVsFullClaimKrw: bestNet - netBenefit,
        };
      }
    }
  }

  return {
    decision,
    generation,
    generationLabel: gen.label,
    visitType,
    sessionCount: sessions,
    perSessionCostKrw: perCost,
    treatmentCostKrw: totalCost,
    copayKrw: totalCopay,
    expectedPayoutKrw: expectedPayout,
    ytdBeforeKrw: ytdBefore,
    ytdAfterKrw: ytdAfter,
    tierBefore,
    tierAfter,
    nextYearExtraPremiumKrw: extraPremium,
    netBenefitKrw: netBenefit,
    remainingHeadroomKrw: remainingHeadroom,
    splitStrategy,
  };
}
