/** 前端 route registry smoke：路由、权限、API method 三要素缺一不可。 */
import { ERP_NAVIGATION } from "../../MAPstore/webfront/apps/erp/src/navigation";
import { CONSOLE_NAVIGATION } from "../apps/console/src/navigation";

function check(name: string, rows: Array<{ route: string; permission: string; apiMethods: string[] }>) {
  for (const row of rows) {
    if (!row.route || !row.permission || !row.apiMethods.length) {
      throw new Error(`${name} route registry incomplete: ${JSON.stringify(row)}`);
    }
  }
}

check("erp", ERP_NAVIGATION);
check("console", CONSOLE_NAVIGATION);
console.log(`route smoke ok: erp=${ERP_NAVIGATION.length} console=${CONSOLE_NAVIGATION.length}`);
