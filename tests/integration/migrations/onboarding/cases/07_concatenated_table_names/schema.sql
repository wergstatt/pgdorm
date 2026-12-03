CREATE TABLE orderstatus (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE account (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);

CREATE TABLE shippingaddress (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);
CREATE INDEX shippingaddress_account_id ON shippingaddress (account_id);

CREATE TABLE tag (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE "order" (
    id SERIAL NOT NULL PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
    status_id INTEGER NOT NULL REFERENCES orderstatus(id)
);
CREATE INDEX order_account_id ON "order" (account_id);
CREATE INDEX order_status_id ON "order" (status_id);

CREATE TABLE ordertag (
    order_id INTEGER NOT NULL REFERENCES "order"(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, tag_id)
);
CREATE INDEX ordertag_order_id ON ordertag (order_id);
CREATE INDEX ordertag_tag_id ON ordertag (tag_id);
