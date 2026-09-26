/** 前端 route registry smoke：路由、权限、API method 三要素缺一不可。 */
import { CONSOLE_NAVIGATION } from "../apps/console/src/navigation";

function check(name: string, rows: Array<{ route: string; permission: string; apiMethods: string[] }>) {
  for (const row of rows) {
    if (!row.route || !row.permission || !row.apiMethods.length) {
      throw new Error(`${name} route registry incomplete: ${JSON.stringify(row)}`);
    }
  }
}

check("console", CONSOLE_NAVIGATION);
console.log(`route smoke ok: console=${CONSOLE_NAVIGATION.length}`);
