// Exercise the real Withdrawal Slip script with mocked Frappe Desk primitives.
// This is a client logic test, not a browser or real Frappe UI integration test.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");
const source = fs.readFileSync(process.argv[2], "utf8");
const buttons = new Map(), dialogs = [], messages = [], calls = [], confirmations = [], alerts = [], history = [];
let handlers, failPosting = false, reloads = 0;
const context = {item_code: "CI-BEARING-001", issued_qty: 3, returned_qty: 1,
    remaining_qty: 2, unit_cost_cents: 12500,
    records: [{name: "ci-return-001", receipt: "SE-001", quantity: 1, cost_cents: 12500, reversed: false, can_reverse: true},
      {name: "<unsafe>", receipt: "<receipt>", quantity: 1, cost_cents: 12500, reversed: true, can_reverse: false}]};
const frappe = {
    session: {user: "stockroom@example.invalid"}, user_roles: ["Stockroom Personnel"],
    ui: {form: {on(name, obj) { if (name === "Withdrawal Slip") handlers = obj; }},
        Dialog: class {
            constructor(options) {
                this.options = options; this.hidden = false; this.disabled = false;
                this.fields_dict = {history: {$wrapper: {empty() { history.length = 0; return this; }}}};
                dialogs.push(this);
            }
            show() {}
            hide() {this.hidden = true;}
            get_primary_btn() {return {prop: (key, value) => {assert.equal(key,"disabled"); this.disabled=value;}};}
        }},
    msgprint: message => messages.push(message),
    show_alert: alert => alerts.push(alert),
    confirm: (message, yes, no) => confirmations.push({message, yes, no}),
    async call(opts) {
        calls.push(opts);
        assert.equal(opts.type,"POST");
        if (opts.method.endsWith("get_return_context")) return {message:context};
        if (failPosting) throw Error("simulated lost response");
        return {message:{submitted:1,name:opts.args.request_id}};
    }
};
const frm = {doc:{name:"WS-001",owner:"preparer@example.invalid",status:"Fully Issued",
    company:"Alpha",requesting_company:"Alpha",items:[{}]},fields_dict:{},
    is_new:()=>false,is_dirty:()=>false,set_df_property(){},
    add_custom_button(label,fn,group){assert.equal(group,"Stockroom");buttons.set(label,fn);},
    async reload_doc(){reloads++;}};
const sandbox = {frappe,crypto:webcrypto,__:(s,args=[])=>s.replace(/\{(\d+)\}/g,(_,i)=>args[Number(i)]),
    $: tag => {assert.equal(tag,"<div>");return {addClass(){return this;},text(s){history.push(s);return this;},appendTo(){return this;}};}};
vm.createContext(sandbox);
vm.runInContext(source,sandbox);
const refresh=()=>{buttons.clear();handlers.refresh(frm);};
const latest=()=>dialogs.at(-1);
(async()=>{
    refresh(); assert.deepEqual([...buttons.keys()],["Return Materials","View Return History","Reverse Material Return"]);
    for(const user of ["Guest","Administrator",frm.doc.owner]){
        frappe.session.user=user;refresh();assert.equal(buttons.size,0);
    }
    frappe.session.user="stockroom@example.invalid";
    frappe.user_roles=["Maintenance Supervisor"];refresh();assert.equal(buttons.size,0);
    frappe.user_roles=["Stockroom Personnel"];
    frm.doc.requesting_company="Beta";refresh();assert.equal(buttons.size,0);
    frm.doc.requesting_company="Alpha";frm.doc.items.push({});refresh();assert.equal(buttons.size,0);
    frm.doc.items.pop();refresh();
    frm.is_dirty=()=>true;await buttons.get("Return Materials")();assert.equal(calls.length,0);
    frm.is_dirty=()=>false;
    await buttons.get("View Return History")();assert.equal(history.length,2);assert(history[1].includes("<unsafe>"));
    await buttons.get("Return Materials")();let d=latest();
    assert(d.options.fields.find(f=>f.fieldname==="cost").read_only);
    for(const qty of ["0","-1","1.5","3","1e0"])d.options.primary_action({requested_qty:qty});
    assert.equal(confirmations.length,0);
    d.options.primary_action({requested_qty:"2"});d.options.primary_action({requested_qty:"2"});
    assert.equal(confirmations.length,1);assert(confirmations[0].message.includes("PHP 250.00"));
    await confirmations[0].yes();await confirmations[0].yes();
    let writes=calls.filter(c=>c.method.endsWith("submit_return"));assert.equal(writes.length,1);
    assert.equal(writes[0].args.requested_qty,2);assert.match(writes[0].args.request_id,/^return-[a-f0-9]{32}$/);
    assert.deepEqual(Object.keys(writes[0].args).sort(),["request_id","requested_qty","withdrawal_slip"]);
    assert(d.hidden&&d.disabled);assert.equal(reloads,1);assert.equal(alerts.length,1);
    await buttons.get("Reverse Material Return")();d=latest();
    assert.equal(d.options.fields.find(f=>f.fieldname==="material_return").options.join(","),"ci-return-001");
    d.options.primary_action({material_return:"<unsafe>",reason:"x"});
    d.options.primary_action({material_return:"ci-return-001",reason:" "});
    assert.equal(confirmations.length,1);
    d.options.primary_action({material_return:"ci-return-001",reason:"Corrected physical receipt"});
    assert.equal(confirmations.length,2);await confirmations[1].yes();
    writes=calls.filter(c=>c.method.endsWith("submit_reversal"));assert.equal(writes.length,1);
    assert.equal(writes[0].args.material_return,"ci-return-001");assert.equal(reloads,2);
    await buttons.get("Return Materials")();d=latest();failPosting=true;
    d.options.primary_action({requested_qty:"1"});await confirmations.at(-1).yes();
    const count=calls.length;d.options.primary_action({requested_qty:"1"});assert.equal(calls.length,count);
    assert(d.hidden);assert(messages.at(-1).includes("check Return History"));
    assert.equal(alerts.length,2);assert.equal(reloads,2);
    console.log("PASS: Withdrawal Slip return dialog logic, visibility, history text, quantity/reversal validation, confirmation, duplicate-click and uncertain-response handling");
})().catch(e=>{console.error(e);process.exitCode=1;});
