/** Commerce frontend route registry smoke, independent from Thor source. */
import { ERP_NAVIGATION } from "../apps/erp/src/navigation";
import { erpApi } from "../apps/erp/src/api";

const availableMethods = new Set(Object.keys(erpApi({} as Parameters<typeof erpApi>[0])));

for (const row of ERP_NAVIGATION) {
  if (!row.route || !row.permission || !row.apiMethods.length) {
    throw new Error(`erp route registry incomplete: ${JSON.stringify(row)}`);
  }
  for (const method of row.apiMethods) {
    if (!availableMethods.has(method)) {
      throw new Error(`erp route ${row.route} references unknown API method ${method}`);
    }
  }
}

console.log(`route smoke ok: erp=${ERP_NAVIGATION.length}`);
