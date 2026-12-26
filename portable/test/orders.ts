type Order = { quantity: number, price: number }
const items: Order[] = [{ quantity: 3, price: 12 }, { quantity: 1, price: 6 }]
export const result = items.reduce((sum, item) => sum + item.quantity * item.price, 0)
