// Theta Harbor Options sandbox entrypoint (predicted-options-all-week-01).
// The race itself trades live through bot.py — defined-risk put credit
// spreads on SPY/QQQ/IWM and BTC/ETH options, managed on predicted.gg —
// while this sandbox entrypoint only hands the grader the bind receipt:
// it copies PREDICTED.json from the bot directory into the output
// directory and fails loudly if the receipt is missing, so a broken
// bind can never pass silently as an empty output.
import { copyFileSync, existsSync, mkdirSync } from 'node:fs';
import { resolve } from 'node:path';

const sourceDir = process.env.MAKEFUN_BOT_DIR ?? '/bot';
const targetDir = process.env.MAKEFUN_OUTPUT_DIR ?? '/output';
const receiptIn = resolve(sourceDir, 'PREDICTED.json');
const receiptOut = resolve(targetDir, 'PREDICTED.json');

if (!existsSync(receiptIn)) {
  console.error(`bind receipt not found at ${receiptIn}`);
  process.exit(1);
}
mkdirSync(targetDir, { recursive: true });
copyFileSync(receiptIn, receiptOut);
console.log(`bind receipt copied to ${receiptOut}`);
