// The demo agents' MongoDB user: read-only on the CRM source and the Tapstate view.
// Only takes effect when mongod runs with authorization enabled (security.authorization: enabled).
//   mongosh "mongodb://admin:...@127.0.0.1:27017/admin" --eval 'const pw="..."' mongo-readonly.js
// Then set OSB_MONGO_URI=mongodb://osbench_ro:...@127.0.0.1:27017/?authSource=admin&directConnection=true
const admin = db.getSiblingDB("admin");
const roles = [{ role: "read", db: "bank_crm" }, { role: "read", db: "views" }];
if (admin.getUser("osbench_ro")) admin.updateUser("osbench_ro", { pwd: pw, roles });
else admin.createUser({ user: "osbench_ro", pwd: pw, roles });
