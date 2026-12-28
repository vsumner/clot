interface Invoice { id: string, paid: boolean }
const invoices: Invoice[] = [{ id: "A", paid: true }, { id: "B", paid: false }, { id: "C", paid: true }]
export const result = invoices.filter(invoice => invoice.paid).length + " invoices"
